# Opensearch indexes used by the v2 spatial grid API.
# Written by the "ingest-class-scores-sqs" Lambda, keep the mappings in sync with
# aws-pipeline/lambdas/ingest-class-scores-sqs/app.py
# See opensearch/INDEX_SCHEMAS.md for examples.
# The index names are set by the OPENSEARCH_*_INDEX settings.
import re

from django.conf import settings

SCORES_INDEX_NAME = settings.OPENSEARCH_SCORES_INDEX

# Per-Bin summary index. One document per Bin (_id = binPid).
# "speciesCounts" holds the number of images classified as each species by each
# model: {species: {modelId: count}}.
# "speciesScores" holds a histogram of those images' scores in 0.01 buckets:
# {species: {modelId: [[bucket, count], ...]}}, bucket = floor(score * 100), 0-99.
# Both are stored in _source only (enabled: false) so dynamic species/model keys
# don't add fields to the index mapping.
# "h" holds the same histograms as doc values so the spatial grid can be aggregated
# in Opensearch: {species: {modelId: [bucket * 1000000 + count, ...]}}. Each
# h.{species}.{modelId} is its own field (not indexed, doc values only), so the
# mapping grows with the number of species/models and needs a higher field limit.
# "i" holds each model's images of the target species as doc values, so the model
# agreement can be checked image by image: {species: {modelId: [imageNumber * 100 + bucket, ...]}}
# Only TargetSpecies have "i" fields, the ingest Lambda gets them from the HABhub API.
# Only images with a score >= IMAGE_MIN_SCORE are stored, to keep the fields small for
# common species, so the API can't apply a lower score threshold.
# "t" holds each model's images with a tagged label of a target species, ex:
# "Pseudo-nitzschia_TAG_3cell", under the target species: {species: {modelId:
# [(imageNumber * 100 + cells) * 100 + bucket, ...]}}. They count as that species,
# as the number of cells in the tag (see label_cells()).
SUMMARY_INDEX_NAME = settings.OPENSEARCH_SUMMARY_INDEX
HISTOGRAM_BUCKET_FACTOR = 1000000
IMAGE_BUCKET_FACTOR = 100
# minimum score of the images stored in the "i" fields, and its score bucket
# Keep in sync with the ingest Lambda
IMAGE_MIN_SCORE = 0.5
IMAGE_MIN_BUCKET = round(IMAGE_MIN_SCORE * 100)
SUMMARY_FIELDS_LIMIT = 10000
SUMMARY_INDEX_BODY = {
    "settings": {
        "number_of_shards": 1,
        "number_of_replicas": 1,
        "index.mapping.total_fields.limit": SUMMARY_FIELDS_LIMIT,
    },
    "mappings": {
        "dynamic_templates": [
            {
                "histograms": {
                    "path_match": "h.*",
                    "match_mapping_type": "long",
                    "mapping": {"type": "long", "index": False, "doc_values": True},
                }
            },
            {
                "images": {
                    "path_match": "i.*",
                    "match_mapping_type": "long",
                    "mapping": {"type": "long", "index": False, "doc_values": True},
                }
            },
            {
                "tagged_images": {
                    "path_match": "t.*",
                    "match_mapping_type": "long",
                    "mapping": {"type": "long", "index": False, "doc_values": True},
                }
            },
        ],
        "properties": {
            "binPid": {"type": "keyword"},
            "datasetId": {"type": "keyword"},
            "sampleTime": {"type": "date"},
            "dateUpdated": {"type": "date"},
            "point": {"type": "geo_point"},
            "mlAnalyzed": {"type": "float"},
            "modelIds": {"type": "keyword"},
            "speciesCounts": {"type": "object", "enabled": False},
            "speciesScores": {"type": "object", "enabled": False},
            "h": {"type": "object"},
            "i": {"type": "object"},
            "t": {"type": "object"},
        },
    },
}

# Human annotations of IFCB images from EcoTaxa projects, written by the
# sync_ecotaxa_annotations task (habhub/ifcb_datasets/ecotaxa.py).
# One document per EcoTaxa object (_id = projectId_objectId). The EcoTaxa object
# orig_id is the IFCB image pid, so the annotations join the other indexes on
# imagePid/binPid. Only validated and dubious objects are stored, "status" says which.
# "species" is the TargetSpecies the EcoTaxa category is mapped to (EcotaxaTaxon in
# the HABhub admin), null for categories that aren't a TargetSpecies.
ANNOTATIONS_INDEX_NAME = settings.OPENSEARCH_ANNOTATIONS_INDEX
ANNOTATION_VALIDATED = "validated"
ANNOTATION_DUBIOUS = "dubious"
ANNOTATION_STATUSES = (ANNOTATION_VALIDATED, ANNOTATION_DUBIOUS)
ANNOTATIONS_INDEX_BODY = {
    "settings": {"number_of_shards": 1, "number_of_replicas": 1},
    "mappings": {
        "dynamic": "strict",
        "properties": {
            "imagePid": {"type": "keyword"},
            "binPid": {"type": "keyword"},
            "imageNumber": {"type": "integer"},
            "datasetId": {"type": "keyword"},
            "sampleTime": {"type": "date"},
            "point": {"type": "geo_point"},
            "status": {"type": "keyword"},
            "species": {"type": "keyword"},
            "taxonId": {"type": "integer"},
            "taxonName": {"type": "keyword"},
            "taxonLineage": {"type": "keyword"},
            "annotatedAt": {"type": "date"},
            "projectId": {"type": "integer"},
            "objectId": {"type": "long"},
            "syncedAt": {"type": "date"},
        },
    },
}


def create_index(os_client, index_name, index_body):
    if not os_client.indices.exists(index=index_name):
        # ignore error if the index was just created by the ingest Lambda
        os_client.indices.create(index=index_name, body=index_body, ignore=400)
    # add any fields missing from an existing index. Needs to run before the
    # ingest Lambda writes a new field, or its dynamic keys would be mapped
    os_client.indices.put_mapping(index=index_name, body=index_body["mappings"])


def create_summary_index(os_client):
    create_index(os_client, SUMMARY_INDEX_NAME, SUMMARY_INDEX_BODY)
    # the field limit can't be set by put_mapping, update it on an existing index
    os_client.indices.put_settings(
        index=SUMMARY_INDEX_NAME,
        body={"index.mapping.total_fields.limit": SUMMARY_FIELDS_LIMIT},
    )


def create_annotations_index(os_client):
    create_index(os_client, ANNOTATIONS_INDEX_NAME, ANNOTATIONS_INDEX_BODY)


def build_histogram_fields(species_scores):
    # encode the summary "speciesScores" histograms as the "h" doc value fields
    # Keep in sync with the ingest Lambda
    return {
        species: {
            model: [bucket * HISTOGRAM_BUCKET_FACTOR + count for bucket, count in histogram]
            for model, histogram in model_scores.items()
        }
        for species, model_scores in species_scores.items()
    }


def score_bucket(score):
    # 0.01 wide score bucket. The small offset keeps float32 scores like 0.7
    # (stored as 0.69999999) in the right bucket.
    # Keep in sync with score_bucket() in the ingest Lambda
    return min(int(float(score) * 100 + 0.0001), 99)


# Classifier labels can have tags after the species name, separated by "_TAG_", ex:
# "Pseudo-nitzschia_TAG_3cell" or "Alexandrium_catenella_TAG_2cell_TAG_chain". A
# tagged label counts as its species when the name before the first tag is a
# TargetSpecies ID, as the number of cells in the tags: "<n>cell" is n cells,
# "doublet" is 2 and other tags are 1.
# Keep in sync with the ingest Lambda
TAG_SEPARATOR = "_TAG_"
TAG_CELLS_FACTOR = 100
MAX_TAG_CELLS = TAG_CELLS_FACTOR - 1
CELL_TAG_RE = re.compile(r"(\d+)cell")


def label_species(label):
    # the species name of a classifier label, without its tags
    return label.split(TAG_SEPARATOR, 1)[0]


def label_cells(label):
    # the number of cells a classifier label counts as
    cells = 1
    for tag in label.split(TAG_SEPARATOR)[1:]:
        match = CELL_TAG_RE.fullmatch(tag)
        if match:
            cells = max(cells, int(match.group(1)))
        elif tag == "doublet":
            cells = max(cells, 2)
    return max(1, min(cells, MAX_TAG_CELLS))


def build_tag_fields(species_images):
    # encode {species: {modelId: [(imageNumber, cells, bucket), ...]}} as the "t" doc value fields
    # Keep in sync with the ingest Lambda
    return {
        species: {
            model: sorted(
                (image * TAG_CELLS_FACTOR + cells) * IMAGE_BUCKET_FACTOR + bucket
                for image, cells, bucket in images
            )
            for model, images in model_images.items()
        }
        for species, model_images in species_images.items()
    }


def build_image_fields(species_images):
    # encode {species: {modelId: [(imageNumber, bucket), ...]}} as the "i" doc value fields
    # Keep in sync with the ingest Lambda
    return {
        species: {
            model: sorted(image * IMAGE_BUCKET_FACTOR + bucket for image, bucket in images)
            for model, images in model_images.items()
        }
        for species, model_images in species_images.items()
    }


# Painless function to calculate a Bin's species results from the summary index doc
# values. The model agreement is checked image by image from the "i" fields: an image
# counts for a species if enough of the models run on the Bin classified it as that
# species with a score >= the species' threshold, set by params.agreement:
#   any:      at least one model
#   majority: at least half of the models
#   strict:   at least 80% of the models
# A single model run on a Bin counts for all three. Images with a tagged label of the
# species ("t" fields) count too, as their number of cells, the median (rounded
# down) of the agreeing models' cell counts. The cell concentration is the number
# of cells in the images that count / mlAnalyzed * 1000.
# The votes are counted by walking each model's sorted image list together (a merge)
# with primitive arrays, which is much faster than counting in a map for common species.
# Shared by the grid aggregation (list views) and the Bin results script field
# (detail views) so all use the same rule. Math.rint rounds half to even like
# Python round() and PostGIS ST_SnapToGrid().
# Returns null for Bins without a point or volume, otherwise
#   ['modelsRun': int, 'modelsRequired': int,
#    'species': {species: ['value': long, 'imageCount': long, 'cellCount': long,
#                          'modelsAgreed': int,
#                          'images': [[imageNumber, votes, maxBucket, cells], ...] (only if params.includeImages)]}]
# "modelsRequired" is the number of models that need to find an image, "modelsAgreed"
# the number of models that found any image of the species above its threshold.
# params:
#   species: species IDs
#   minBuckets: {species: round(threshold * 100)}
#   agreement: "any", "majority" or "strict"
#   models: optional list of model IDs to use, omitted for all models
#           (script params can't contain nulls)
#   includeImages: optional, true to return the images that count
#   modelCounts: optional, true to also return each model's images and cells
#                ('modelCounts': [[modelId, images, cells], ...]) and the images and
#                cells with enough votes for each agreement level
#                ('agreementCounts': {any|majority|strict: [images, cells]})
#   annotatedSpecies: optional {binPid: [species IDs]}, only return the species a Bin
#                     is annotated as (Bins missing from it return no species)
BIN_RESULT_FUNCTION = """
Map binResult(Map doc, Map params) {
    if (doc['mlAnalyzed'].size() == 0 || doc['point'].size() == 0) {
        return null;
    }
    // doc values are float32, round to the original mL value
    double mlAnalyzed = Math.round(doc['mlAnalyzed'].value * 1000000.0) / 1000000.0;
    if (mlAnalyzed == 0) {
        return null;
    }

    List modelIds = new ArrayList();
    for (def model : doc['modelIds']) {
        if (!params.containsKey('models') || params.models.contains(model)) {
            modelIds.add(model);
        }
    }
    int modelsRun = modelIds.size();

    // number of models that need to find an image for it to count, at least 1:
    // any: 1, majority: at least half (ceil(N / 2)), strict: at least 80% (ceil(4N / 5))
    // (Math.max is overloaded, Painless can't pick one)
    int majorityRequired = modelsRun < 2 ? 1 : (modelsRun + 1) / 2;
    int strictRequired = modelsRun < 2 ? 1 : (modelsRun * 4 + 4) / 5;
    int modelsRequired = 1;
    if (params.agreement == 'strict') {
        modelsRequired = strictRequired;
    } else if (params.agreement == 'majority') {
        modelsRequired = majorityRequired;
    }
    boolean includeImages = params.containsKey('includeImages') && params.includeImages;
    boolean modelCounts = params.containsKey('modelCounts') && params.modelCounts;
    // models needed for each agreement level, for modelCounts
    int[] levelRequired = new int[] {1, majorityRequired, strictRequired};

    // the species the Bin is annotated as, null to use all species
    List annotatedSpecies = null;
    if (params.containsKey('annotatedSpecies')) {
        annotatedSpecies = params.annotatedSpecies.get(doc['binPid'].value);
        if (annotatedSpecies == null) {
            annotatedSpecies = new ArrayList();
        }
    }

    Map speciesResults = new HashMap();
    for (def species : params.species) {
        if (annotatedSpecies != null && !annotatedSpecies.contains(species)) {
            continue;
        }
        int minBucket = params.minBuckets.get(species);
        // each model's images above the threshold, packed one model after another
        // into the same arrays. A model's images come from the "i" field (1 cell
        // each) and the "t" field (tagged labels, with their number of cells). Doc
        // values are sorted and image numbers are the high digits, so each field is
        // in image order, and a model has one label per image, so the two fields
        // are merged into one ascending list per model.
        // look up each field's doc values once
        def[] fieldValues = new def[modelsRun];
        def[] tagValues = new def[modelsRun];
        int total = 0;
        for (int m = 0; m < modelsRun; m++) {
            String field = 'i.' + species + '.' + modelIds.get(m);
            if (doc.containsKey(field) && doc[field].size() > 0) {
                fieldValues[m] = doc[field];
                total += fieldValues[m].size();
            }
            String tagField = 't.' + species + '.' + modelIds.get(m);
            if (doc.containsKey(tagField) && doc[tagField].size() > 0) {
                tagValues[m] = doc[tagField];
                total += tagValues[m].size();
            }
        }
        long[] images = new long[total];
        long[] buckets = new long[total];
        int[] cells = new int[total];
        int[] starts = new int[modelsRun];
        int[] counts = new int[modelsRun];
        // images and cells each model found, for modelCounts
        long[] modelImages = new long[modelsRun];
        long[] modelCells = new long[modelsRun];
        int modelsAgreed = 0;
        int offset = 0;
        for (int m = 0; m < modelsRun && total > 0; m++) {
            def values = fieldValues[m];
            def tags = tagValues[m];
            int size = values == null ? 0 : values.size();
            int tagSize = tags == null ? 0 : tags.size();
            int count = 0;
            int v = 0;
            int t = 0;
            while (v < size || t < tagSize) {
                long image;
                long bucket;
                int imageCells;
                if (t >= tagSize || (v < size && values.get(v) / 100 <= tags.get(t) / 10000)) {
                    long value = values.get(v);
                    image = value / 100;
                    bucket = value % 100;
                    imageCells = 1;
                    v += 1;
                } else {
                    long value = tags.get(t);
                    image = value / 10000;
                    bucket = value % 100;
                    imageCells = (int) ((value / 100) % 100);
                    t += 1;
                }
                if (bucket >= minBucket) {
                    images[offset + count] = image;
                    buckets[offset + count] = bucket;
                    cells[offset + count] = imageCells;
                    count += 1;
                    modelCells[m] += imageCells;
                }
            }
            modelImages[m] = count;
            if (count > 0) {
                starts[modelsAgreed] = offset;
                counts[modelsAgreed] = count;
                modelsAgreed += 1;
                offset += count;
            }
        }

        long imageCount = 0;
        long cellCount = 0;
        List countedImages = new ArrayList();
        // images and cells with enough votes for each agreement level, for modelCounts
        long[] levelImages = new long[3];
        long[] levelCells = new long[3];
        if (modelsAgreed >= modelsRequired || (modelCounts && modelsAgreed > 0)) {
            if (modelsAgreed == 1 && !includeImages && !modelCounts) {
                // one model's images all count
                imageCount = counts[0];
                for (int i = 0; i < counts[0]; i++) {
                    cellCount += cells[i];
                }
            } else {
                // walk the sorted image lists together, counting the models that
                // found each image
                int[] positions = new int[modelsAgreed];
                // the agreeing models' cell counts for the current image
                int[] voteCells = new int[modelsAgreed];
                boolean remaining = true;
                while (remaining) {
                    long image = Long.MAX_VALUE;
                    for (int m = 0; m < modelsAgreed; m++) {
                        if (positions[m] < counts[m] && images[starts[m] + positions[m]] < image) {
                            image = images[starts[m] + positions[m]];
                        }
                    }
                    if (image == Long.MAX_VALUE) {
                        remaining = false;
                        continue;
                    }
                    int votes = 0;
                    long maxBucket = -1;
                    for (int m = 0; m < modelsAgreed; m++) {
                        int index = starts[m] + positions[m];
                        if (positions[m] < counts[m] && images[index] == image) {
                            // insertion sort, for the median below
                            int c = cells[index];
                            int j = votes;
                            while (j > 0 && voteCells[j - 1] > c) {
                                voteCells[j] = voteCells[j - 1];
                                j -= 1;
                            }
                            voteCells[j] = c;
                            votes += 1;
                            if (buckets[index] > maxBucket) {
                                maxBucket = buckets[index];
                            }
                            positions[m] += 1;
                        }
                    }
                    // the models can disagree on the number of cells, use the
                    // median rounded down
                    int imageCells = voteCells[votes / 2];
                    if (votes % 2 == 0) {
                        imageCells = (voteCells[votes / 2 - 1] + voteCells[votes / 2]) / 2;
                    }
                    if (modelCounts) {
                        for (int level = 0; level < 3; level++) {
                            if (votes >= levelRequired[level]) {
                                levelImages[level] += 1;
                                levelCells[level] += imageCells;
                            }
                        }
                    }
                    if (votes >= modelsRequired) {
                        imageCount += 1;
                        cellCount += imageCells;
                        if (includeImages) {
                            countedImages.add([image, votes, maxBucket, imageCells]);
                        }
                    }
                }
            }
        }
        long concentration = (long) Math.rint(cellCount / mlAnalyzed * 1000);
        Map speciesResult = [
            'value': concentration,
            'imageCount': imageCount,
            'cellCount': cellCount,
            'modelsAgreed': modelsAgreed
        ];
        if (includeImages) {
            speciesResult.put('images', countedImages);
        }
        if (modelCounts) {
            List perModel = new ArrayList();
            for (int m = 0; m < modelsRun; m++) {
                perModel.add([modelIds.get(m), modelImages[m], modelCells[m]]);
            }
            speciesResult.put('modelCounts', perModel);
            speciesResult.put('agreementCounts', [
                'any': [levelImages[0], levelCells[0]],
                'majority': [levelImages[1], levelCells[1]],
                'strict': [levelImages[2], levelCells[2]]
            ]);
        }
        speciesResults.put(species, speciesResult);
    }
    return ['modelsRun': modelsRun, 'modelsRequired': modelsRequired, 'species': speciesResults];
}
"""

# script field returning binResult() for each Bin, used by the detail view
BIN_RESULT_SCRIPT = BIN_RESULT_FUNCTION + "return binResult(doc, params);"

# Scripted metric to build the spatial grid in Opensearch from the summary index doc
# values, so only one result per grid square is returned instead of every Bin.
# For each Bin: snap the point to the grid and calculate binResult(). For each grid
# square: the number of Bins, the number of models run, and each species' number of
# Bins, max/sum value and model agreement at the max value. A species' number of Bins
# is lower than the square's when binResult() leaves it out (params.annotatedSpecies).
# params: binResult() params, and
#   gridLevel: grid square size in degrees
GRID_INIT_SCRIPT = "state.squares = new HashMap();"
GRID_MAP_SCRIPT = BIN_RESULT_FUNCTION + """
def bin = binResult(doc, params);
if (bin == null) {
    return;
}
String key = (long) Math.rint(doc['point'].lon / params.gridLevel) + '|'
    + (long) Math.rint(doc['point'].lat / params.gridLevel);
def square = state.squares.get(key);
if (square == null) {
    square = [
        'bins': 0,
        'singleModelBins': 0,
        'minModelsRun': Integer.MAX_VALUE,
        'maxModelsRun': 0,
        'species': new HashMap()
    ];
    state.squares.put(key, square);
}

int modelsRun = bin.modelsRun;
square.bins += 1;
if (modelsRun == 1) {
    square.singleModelBins += 1;
}
if (modelsRun < square.minModelsRun) {
    square.minModelsRun = modelsRun;
}
if (modelsRun > square.maxModelsRun) {
    square.maxModelsRun = modelsRun;
}

for (def entry : bin.species.entrySet()) {
    long concentration = entry.getValue().value;
    int modelsAgreed = entry.getValue().modelsAgreed;
    def result = square.species.get(entry.getKey());
    if (result == null) {
        result = ['bins': 0, 'max': 0L, 'sum': 0L, 'modelsAgreed': 0, 'modelsRun': 0];
        square.species.put(entry.getKey(), result);
    }
    result.bins += 1;
    result.sum += concentration;
    // ties keep the Bin with the most agreeing models, then the most models run
    if (concentration > result.max || (concentration == result.max && concentration > 0
            && (modelsAgreed > result.modelsAgreed
                || (modelsAgreed == result.modelsAgreed && modelsRun > result.modelsRun)))) {
        result.max = concentration;
        result.modelsAgreed = modelsAgreed;
        result.modelsRun = modelsRun;
    }
}
"""
GRID_COMBINE_SCRIPT = "return state.squares;"
# the summary index has 1 shard, merge squares across shards if that changes
GRID_REDUCE_SCRIPT = """
def squares = new HashMap();
for (def shardSquares : states) {
    if (shardSquares == null) {
        continue;
    }
    for (def entry : shardSquares.entrySet()) {
        def square = squares.get(entry.getKey());
        def other = entry.getValue();
        if (square == null) {
            squares.put(entry.getKey(), other);
            continue;
        }
        square.bins += other.bins;
        square.singleModelBins += other.singleModelBins;
        if (other.minModelsRun < square.minModelsRun) {
            square.minModelsRun = other.minModelsRun;
        }
        if (other.maxModelsRun > square.maxModelsRun) {
            square.maxModelsRun = other.maxModelsRun;
        }
        for (def speciesEntry : other.species.entrySet()) {
            def result = square.species.get(speciesEntry.getKey());
            def otherResult = speciesEntry.getValue();
            if (result == null) {
                square.species.put(speciesEntry.getKey(), otherResult);
                continue;
            }
            result.bins += otherResult.bins;
            result.sum += otherResult.sum;
            if (otherResult.max > result.max || (otherResult.max == result.max && otherResult.max > 0
                    && (otherResult.modelsAgreed > result.modelsAgreed
                        || (otherResult.modelsAgreed == result.modelsAgreed
                            && otherResult.modelsRun > result.modelsRun)))) {
                result.max = otherResult.max;
                result.modelsAgreed = otherResult.modelsAgreed;
                result.modelsRun = otherResult.modelsRun;
            }
        }
    }
}
return squares;
"""
