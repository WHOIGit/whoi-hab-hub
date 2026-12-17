import csv
import io
import json

from djangorestframework_camel_case.render import CamelCaseJSONRenderer
from rest_framework import renderers

# fields named by EcoTaxa project columns, kept as they are instead of camelCased
FREE_COLUMN_FIELDS = ("free_columns", "process_free_columns", "free_column_names")


class EcotaxaJSONRenderer(CamelCaseJSONRenderer):
    json_underscoreize = {"ignore_fields": FREE_COLUMN_FIELDS}


class RowsCSVRenderer(renderers.BaseRenderer):
    """
    CSV (format=csv) of the "rows" the view returns: a list of dicts, one per line,
    with the columns in the order they first appear. Other responses, ex: errors,
    are rendered as JSON.
    Renders the snake_case data, before the camelCase JSON renderer would change it.
    """

    media_type = "text/csv"
    format = "csv"
    charset = "utf-8"

    def render(self, data, accepted_media_type=None, renderer_context=None):
        if not isinstance(data, dict) or "rows" not in data:
            return json.dumps(data, default=str)
        header = []
        seen = set()
        for row in data["rows"]:
            for key in row:
                if key not in seen:
                    seen.add(key)
                    header.append(key)
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=header, restval="")
        writer.writeheader()
        writer.writerows(data["rows"])
        return output.getvalue().encode(self.charset)


EcotaxaRenderers = [EcotaxaJSONRenderer, renderers.BrowsableAPIRenderer, RowsCSVRenderer]
