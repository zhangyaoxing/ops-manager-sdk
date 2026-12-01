import re
from typing import Any

from loguru import logger

from ops_manager_sdk.generator.enum import PARAM_TO_ENUM
from ops_manager_sdk.generator.utils import parse_value, type_mapping


class APIResource:
    def __init__(self, name: str, apis: list[dict[str, Any]]) -> None:
        self.name: str = name
        self.apis: list[dict[str, Any]] = apis

    def _resolve_endpoint(self, endpoint: str) -> tuple[str, str]:
        """Resolve the HTTP method and path from the endpoint strings."""
        parts = endpoint.split()
        if len(parts) != 2:
            raise ValueError(f"Invalid endpoint format: {endpoint}")
        verb: str = parts[0].upper()
        path: str = parts[1]
        logger.debug(f"Resolved endpoint: verb={verb}, path={path}")
        return verb, path

    def _resolve_param_name(self, original_name: str) -> str:
        """Convert a documented parameter name to a Python attribute name."""
        if "-" in original_name:
            param_name: str = original_name.replace("-", "_").lower()
            logger.debug(f"Malformed parameter name: {original_name}. Converted to: {param_name}")
            return param_name
        param_name = re.sub(r"(?<!^)(?=[A-Z][a-z])|(?<=[a-z0-9])(?=[A-Z])", "_", original_name)
        param_name = re.sub(r"[^\w\.]+", "", param_name.lower())
        logger.debug(f"Converted parameter name: {original_name} to {param_name}")
        return param_name

    def _resolve_param_type(
        self, original_name: str, param: dict[str, Any], url: str
    ) -> tuple[str, Any]:
        """Resolve the type of one parameter, replacing it with the declared enum when there is one."""
        param_type: str = type_mapping(param["type"])
        # The default is parsed with the documented type and only then wrapped in the enum.
        default_value: Any = parse_value(param.get("default"), param_type)
        item = next(
            (
                item
                for item in PARAM_TO_ENUM
                if original_name == item["param"]
                and (url in item["urls"] or item["urls"] == "*")
            ),
            None,
        )
        if item is None:
            return param_type, default_value
        enum_name = item["enum"]
        resolved_type = enum_name if "list" not in param_type else f"list[{enum_name}]"
        logger.debug(f"Override parameter type of {original_name} to {resolved_type}")
        if default_value is not None:
            default_value = f"{enum_name}({default_value})"
        return resolved_type, default_value

    @staticmethod
    def _attach_nested_param(
        parent_param: dict[str, Any], nested: dict[str, Any], original_name: str
    ) -> None:
        """Attach one nested parameter to its parent, turning the parent into a class."""
        if "nested_params" not in parent_param:
            parent_param["nested_params"] = []
            parent_param["has_nested_params"] = True
            if "list" in parent_param["type"]:
                parent_param["type"] = f"list[{parent_param['class_name']}]"
            else:
                parent_param["type"] = parent_param["class_name"]
            logger.debug(
                f"Updated parent parameter: {parent_param['name']} type to {parent_param['type']}"
            )
        # Only the leaf name is used for the nested parameter, and a nested parameter
        # never declares its own class.
        nested = {
            key: value for key, value in nested.items() if key != "class_name"
        }
        nested["name"] = nested["name"].split(".")[-1]
        nested["alias"] = original_name.split(".")[-1]
        logger.debug(
            f"Adding nested parameter: {nested['name']} to parent {parent_param['name']}"
        )
        parent_param["nested_params"].append(nested)

    @staticmethod
    def _param_class_name(original_name: str) -> str:
        """Build the pydantic class name that holds one documented parameter."""
        class_name: str = re.sub(r"[^\w]+", "", f"{original_name}Params")
        return class_name[0].upper() + class_name[1:]

    def _resolve_params(
        self, params: list[dict[str, Any]], url: str
    ) -> tuple[bool, list[dict[str, Any]]]:
        """Resolve the parameter name, type, required status,
        and default value from the parameter dictionaries."""
        result: list[dict[str, Any]] = []
        params_required: bool = False
        # Must sort the parameters by name to ensure the parent parameters are always before the nested parameters.
        # Because the nested parameters will be moved into the parent parameters.
        params_sorted = sorted(params, key=lambda x: x["name"])
        parent_param: dict[str, Any] | None = None
        for param in params_sorted:
            required_str: str = param.get("required", "").lower()
            is_required: bool = "required" in required_str and "required if" not in required_str
            original_name: str = param["name"].strip(".").replace("\n", "").strip()
            # The nested parameters reuse the attribute name fragment of their parent.
            param_name: str = self._resolve_param_name(original_name)
            param_type, default_value = self._resolve_param_type(original_name, param, url)
            if is_required:
                params_required = True
            resolved = {
                "name": param_name,
                "class_name": self._param_class_name(original_name),
                "alias": original_name,
                "type": param_type,
                "required": is_required,
                "default": default_value,
                "description": param.get("description", "No description."),
            }
            if "." not in original_name:
                # A top-level parameter starts a new parameter group.
                parent_param = None
                result.append(resolved)
                continue
            if parent_param is None:
                # Because params are sorted by name,
                # The last element in the result must be the parent parameter.
                parent_param = result[-1]
                logger.debug(
                    f"Processing nested parameter: {original_name} with parent {parent_param['name']}"
                )
            self._attach_nested_param(parent_param, resolved, original_name)
        return params_required, result

    def _normalize_api(self, api: dict[str, Any]) -> dict[str, Any]:
        """Convert one documented API endpoint into the structure used by the code generator."""
        verb, path = self._resolve_endpoint(api["endpoints"][0])
        base_url = api.get("base_url", "")
        doc_url = api["doc_url"]
        path_required, path_params = self._resolve_params(api.get("path_params", []), url=doc_url)
        query_required, query_params = self._resolve_params(
            api.get("query_params", []), url=doc_url
        )
        body_required, body_params = self._resolve_params(api.get("body_params", []), url=doc_url)
        body_type = str(api.get("body_type", "object")).lower()
        all_params = path_params + query_params + body_params
        return {
            "method_name": re.sub(
                r"^[^a-z0-9]+|[^a-z0-9]+$", "", re.sub(r"[^\w]+", "_", api["name"].lower())
            ),
            "params_class_name": re.sub(r"[^\w]+", "", api["name"].title()),
            "verb": verb,
            "path": f"{base_url}{path}",
            "path_params": {
                "required": path_required,
                "needed": len(path_params) > 0,
                "params": path_params,
            },
            "query_params": {
                "required": query_required,
                "needed": len(query_params) > 0,
                "params": query_params,
            },
            "body_params": {
                "required": body_required,
                "needed": len(body_params) > 0 or body_type == "any",
                "params": body_params,
            },
            "body_type": body_type,
            "need_datetime": any(param["type"] == "datetime" for param in all_params),
            "doc": (
                f"""
## {api['title']}
### Document:
[{api['name']}]({doc_url})
### Endpoint:
`{api["endpoints"][0]}`
### Description
{api.get('description', '')}"""
            ),
        }

    def normalize_doc_data(self) -> tuple[str, list[dict[str, Any]]]:
        """Pre-process the API documentation to extract information for code generation."""
        class_name: str = re.sub(r"[^\w]+", "", f"{self.name}Resource")
        return class_name, [self._normalize_api(api) for api in self.apis]
