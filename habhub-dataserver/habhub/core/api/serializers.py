from rest_framework import serializers

from ..models import MapBookmark, TargetSpecies, DataLayer
from habhub.stations.models import Datapoint
from habhub.ifcb_datasets.models import Bin
from habhub.closures.models import ClosureNotice


class TargetSpeciesSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="species_id")

    class Meta:
        model = TargetSpecies
        fields = (
            "id",
            "display_name",
            "syndrome",
            "primary_color",
            "color_gradient",
            "species_environment",
            "species_type",
            "species_subtype",
        )


class DataLayerSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="layer_id")

    class Meta:
        model = DataLayer
        fields = ("id", "name")


class MapBookmarkSerializer(serializers.ModelSerializer):
    species = serializers.ListField(child=serializers.CharField())
    data_layers = serializers.ListField(child=serializers.CharField())
    # start_date = serializers.SerializerMethodField("get_start_date")

    class Meta:
        model = MapBookmark
        fields = (
            "id",
            "start_date",
            "end_date",
            "species",
            "data_layers",
            "latitude",
            "longitude",
            "zoom",
            "seasonal",
            "exclude_month_range",
            "max_mean",
            "active_features",
            "relative_date_range",
            "agreement",
            "bbox_sw",
            "bbox_ne",
        )

    def validate(self, data):
        # the map view bounding box needs both corners, see get_bounding_box()
        # for how the API applies it
        bbox_sw = data.get("bbox_sw", getattr(self.instance, "bbox_sw", None))
        bbox_ne = data.get("bbox_ne", getattr(self.instance, "bbox_ne", None))
        if bool(bbox_sw) != bool(bbox_ne):
            raise serializers.ValidationError("bbox_sw and bbox_ne must be set together")
        if bbox_sw and bbox_ne:
            for field, corner in (("bbox_sw", bbox_sw), ("bbox_ne", bbox_ne)):
                if len(corner) != 2:
                    raise serializers.ValidationError({field: "Must be [longitude, latitude]"})
                if not -90 <= corner[1] <= 90:
                    raise serializers.ValidationError({field: "Latitude must be between -90 and 90"})
            if bbox_sw[1] > bbox_ne[1]:
                raise serializers.ValidationError({"bbox_sw": "Must be south of bbox_ne"})
        return data

    def to_representation(self, obj):
        rep = super().to_representation(obj)
        # need to change the start/end dates if this is a relative date range bookmark
        if obj.relative_date_range:
            start_date, end_date = obj.get_date_range()
            # format the dates like the other datetime fields. The browsable API
            # form expects strings, raw datetimes break it
            rep["start_date"] = self.fields["start_date"].to_representation(start_date)
            rep["end_date"] = self.fields["end_date"].to_representation(end_date)
        return rep


class DatapointSerializer(serializers.ModelSerializer):
    timestamp = serializers.DateTimeField()
    data_count = serializers.IntegerField()
    density_percentage = serializers.DecimalField(max_digits=3, decimal_places=2)

    class Meta:
        model = Datapoint
        fields = (
            "timestamp",
            "data_count",
            "density_percentage",
        )


class BinSerializer(serializers.ModelSerializer):
    timestamp = serializers.DateTimeField()
    data_count = serializers.IntegerField()
    density_percentage = serializers.DecimalField(max_digits=3, decimal_places=2)

    class Meta:
        model = Bin
        fields = (
            "timestamp",
            "data_count",
            "density_percentage",
        )


class ClosureNoticeSerializer(serializers.ModelSerializer):
    timestamp = serializers.DateField()
    data_count = serializers.IntegerField()
    density_percentage = serializers.DecimalField(max_digits=3, decimal_places=2)

    class Meta:
        model = ClosureNotice
        fields = (
            "timestamp",
            "data_count",
            "density_percentage",
        )
