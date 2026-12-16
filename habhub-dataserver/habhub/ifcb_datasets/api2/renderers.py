import csv
import io
import json

from rest_framework import renderers

AGREEMENT_LEVELS = ("any", "majority", "strict")


class BinsCSVRenderer(renderers.BaseRenderer):
    """
    The ifcb-bins list and spatial grid detail as CSV (format=csv), one row per Bin with each species'
    results as columns named "<species> <field>". With model_counts=true it adds
    each model's image count ("<species> <modelId> image_count", empty if the
    model wasn't run on the Bin) and the images and cells with enough votes for
    each agreement level.
    Renders the snake_case data, before the camelCase JSON renderer would change it.
    """

    media_type = "text/csv"
    format = "csv"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        features = data.get("features") if isinstance(data, dict) else None
        if isinstance(data, dict) and data.get("type") == "Feature":
            # the detail view
            features = [data]
        if features is None:
            # errors, ex: an invalid param
            return json.dumps(data)

        species_ids = []
        models = {}
        for feature in features:
            for species_data in feature["properties"]["cell_concentration_data"]:
                species = species_data["species"]
                if species not in models:
                    species_ids.append(species)
                    models[species] = set()
                for model in species_data.get("model_counts", []):
                    models[species].add(model["model_id"])
        model_counts = any(
            "agreement_counts" in species_data
            for feature in features
            for species_data in feature["properties"]["cell_concentration_data"]
        )

        header = [
            "sample_time", "latitude", "longitude", "bin", "dataset_id",
            "ml_analyzed", "models_run", "models_required",
        ]
        for species in species_ids:
            header += [
                f"{species} cell_concentration",
                f"{species} image_count",
                f"{species} cell_count",
                f"{species} models_agreed",
            ]
            if model_counts:
                header += [f"{species} {model} image_count" for model in sorted(models[species])]
                for level in AGREEMENT_LEVELS:
                    header += [f"{species} {level} image_count", f"{species} {level} cell_count"]

        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(header)
        for feature in features:
            properties = feature["properties"]
            lng, lat = feature["geometry"]["coordinates"][:2]
            row = [
                properties["sample_time"], lat, lng, properties["pid"],
                properties["dataset_id"], properties["ml_analyzed"],
                properties["models_run"], properties["models_required"],
            ]
            results = {data["species"]: data for data in properties["cell_concentration_data"]}
            for species in species_ids:
                result = results.get(species, {})
                row += [
                    result.get("cell_concentration", ""),
                    result.get("image_count", ""),
                    result.get("cell_count", ""),
                    result.get("models_agreed", ""),
                ]
                if model_counts:
                    by_model = {
                        model["model_id"]: model["image_count"]
                        for model in result.get("model_counts", [])
                    }
                    row += [by_model.get(model, "") for model in sorted(models[species])]
                    levels = result.get("agreement_counts", {})
                    for level in AGREEMENT_LEVELS:
                        counts = levels.get(level, {})
                        row += [counts.get("image_count", ""), counts.get("cell_count", "")]
            writer.writerow(row)
        return output.getvalue().encode(self.charset)
