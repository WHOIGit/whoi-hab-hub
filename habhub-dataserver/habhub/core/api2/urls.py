from django.urls import path, include
from rest_framework.routers import DefaultRouter
from habhub.ifcb_datasets.api2.views import (
    SpeciesScoresIndexViewSet,
    IfcbFixedMetricsViewSet,
    IfcbSpatialGridViewSet,
    IfcbBinViewSet,
    IfcbBinLocationsViewSet,
)
from habhub.ecotaxa.api.views import (
    EcotaxaObjectViewSet,
    EcotaxaProjectViewSet,
    EcotaxaSpatialGridViewSet,
    EcotaxaTaxonViewSet,
)

# Create a router and register our viewsets with it.
router = DefaultRouter()
router.register(
    r"ifcb-species-scores", SpeciesScoresIndexViewSet, "ifcb-species-scores"
)
router.register(r"ifcb-fixed-metrics", IfcbFixedMetricsViewSet, "ifcb-fixed-metrics")
router.register(r"ifcb-spatial-grid", IfcbSpatialGridViewSet, "ifcb-spatial-grid")
router.register(r"ifcb-bins", IfcbBinViewSet, "ifcb-bins")
router.register(
    r"ifcb-bin-locations", IfcbBinLocationsViewSet, "ifcb-bin-locations"
)

# EcoTaxa data layer
router.register(r"ecotaxa-objects", EcotaxaObjectViewSet, "ecotaxa-objects")
router.register(r"ecotaxa-spatial-grid", EcotaxaSpatialGridViewSet, "ecotaxa-spatial-grid")
router.register(r"ecotaxa-taxa", EcotaxaTaxonViewSet, "ecotaxa-taxa")
router.register(r"ecotaxa-projects", EcotaxaProjectViewSet, "ecotaxa-projects")

app_name = "api_v2"
urlpatterns = [
    path("", include(router.urls)),
]
