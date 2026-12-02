from drf_spectacular.openapi import AutoSchema


class HabhubAutoSchema(AutoSchema):
    """
    Groups the API docs by version and resource, ex: "v2 ifcb-bins" and
    "v1 map-bookmarks", instead of mixing the v1 and v2 endpoints with the same name.
    """

    def get_tags(self):
        # path like /api/v2/ifcb-bins/{id}/ or /api/v1/core/map-bookmarks/
        parts = [part for part in self.path.split("/") if part]
        if len(parts) < 3 or parts[0] != "api":
            return super().get_tags()
        version, resource = parts[1], parts[2]
        if resource == "core" and len(parts) > 3:
            resource = parts[3]
        return [f"{version} {resource}"]
