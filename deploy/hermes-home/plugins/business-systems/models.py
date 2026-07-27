"""Secret-free data contracts for heterogeneous business integrations."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable


@dataclass(frozen=True)
class CredentialRef:
    """Reference to credentials stored outside the business-system catalog."""

    provider: str
    auth_type: str = "none"

    def to_dict(self) -> Dict[str, str]:
        return {"provider": self.provider, "auth_type": self.auth_type}

    @classmethod
    def from_dict(
        cls,
        raw: Any,
        *,
        default_provider: str,
        default_auth_type: str = "none",
    ) -> "CredentialRef":
        value = raw if isinstance(raw, dict) else {}
        return cls(
            provider=str(value.get("provider") or default_provider),
            auth_type=str(value.get("auth_type") or default_auth_type),
        )


@dataclass(frozen=True)
class OperationParameter:
    name: str
    location: str = "query"
    required: bool = False
    description: str = ""
    value_format: str = ""
    example: Any = None

    def to_dict(self) -> Dict[str, Any]:
        result = {
            "name": self.name,
            "in": self.location,
            "required": self.required,
            "description": self.description,
            "format": self.value_format,
        }
        if self.example is not None:
            result["example"] = self.example
        return result

    @classmethod
    def from_dict(cls, raw: Any) -> "OperationParameter":
        value = raw if isinstance(raw, dict) else {}
        name = str(value.get("name") or "").strip()
        location = str(value.get("in") or value.get("location") or "query").strip()
        if not name or location not in {"path", "query", "body"}:
            raise ValueError("invalid operation parameter")
        example = value.get("example")
        if not isinstance(example, (str, int, float, bool, type(None))):
            example = None
        if isinstance(example, str):
            example = example[:200]
        return cls(
            name=name[:80],
            location=location,
            required=bool(value.get("required")),
            description=str(value.get("description") or "")[:240],
            value_format=str(value.get("format") or "")[:64],
            example=example,
        )


@dataclass(frozen=True)
class OperationDefinition:
    id: str
    method: str
    path: str
    summary: str = ""
    parameters: tuple[OperationParameter, ...] = ()
    rows_path: str = ""
    response_shape: str = "rows"
    source: str = "manual"
    response_fields: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    confidence: float = 1.0
    request_encoding: str = ""
    dependencies: tuple[str, ...] = ()
    evidence: tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "method": self.method,
            "path": self.path,
            "summary": self.summary,
            "parameters": [item.to_dict() for item in self.parameters],
            "rows_path": self.rows_path,
            "response_shape": self.response_shape,
            "source": self.source,
            "response_fields": list(self.response_fields),
            "tags": list(self.tags),
            "confidence": round(float(self.confidence), 3),
            "request_encoding": self.request_encoding,
            "dependencies": list(self.dependencies),
            "evidence": list(self.evidence),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "OperationDefinition":
        value = raw if isinstance(raw, dict) else {}
        operation_id = str(value.get("id") or "").strip()
        method = str(value.get("method") or "GET").strip().upper()
        path = str(value.get("path") or "").strip()
        if not operation_id or method not in {"GET", "POST"} or not path:
            raise ValueError("invalid read-only operation")
        parameters = []
        for item in value.get("parameters") or []:
            try:
                parameters.append(OperationParameter.from_dict(item))
            except ValueError:
                continue
        try:
            confidence = max(0.0, min(1.0, float(value.get("confidence", 1.0))))
        except (TypeError, ValueError):
            confidence = 1.0
        return cls(
            id=operation_id[:96],
            method=method,
            path=path[:500],
            summary=str(value.get("summary") or operation_id)[:240],
            parameters=tuple(parameters[:40]),
            rows_path=str(value.get("rows_path") or "").strip()[:240],
            response_shape=(
                str(value.get("response_shape") or "rows")
                if str(value.get("response_shape") or "rows")
                in {"rows", "record", "metrics", "series", "tree", "options"}
                else "rows"
            ),
            source=str(value.get("source") or "manual")[:64],
            response_fields=tuple(
                str(item)[:128] for item in (value.get("response_fields") or [])[:100]
                if str(item).strip()
            ),
            tags=tuple(
                str(item)[:64] for item in (value.get("tags") or [])[:40]
                if str(item).strip()
            ),
            confidence=confidence,
            request_encoding=(
                str(value.get("request_encoding") or "")
                if str(value.get("request_encoding") or "") in {"", "json", "form"}
                else ""
            ),
            dependencies=tuple(
                str(item)[:96] for item in (value.get("dependencies") or [])[:20]
                if str(item).strip()
            ),
            evidence=tuple(
                str(item)[:240] for item in (value.get("evidence") or [])[:20]
                if str(item).strip()
            ),
        )


@dataclass
class OperationCatalog:
    operations: list[OperationDefinition] = field(default_factory=list)
    source: str = "manual"

    def get(self, operation_id: str) -> OperationDefinition | None:
        return next((item for item in self.operations if item.id == operation_id), None)

    def upsert(self, operation: OperationDefinition) -> None:
        self.operations = [item for item in self.operations if item.id != operation.id]
        self.operations.append(operation)
        self.operations = self.operations[:100]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "operations": [item.to_dict() for item in self.operations],
        }

    @classmethod
    def from_dict(cls, raw: Any, *, legacy_operations: Iterable[Any] = ()) -> "OperationCatalog":
        value = raw if isinstance(raw, dict) else {}
        source_operations = value.get("operations")
        if not isinstance(source_operations, list):
            source_operations = list(legacy_operations or [])
        operations = []
        for item in source_operations:
            try:
                operations.append(OperationDefinition.from_dict(item))
            except ValueError:
                continue
        return cls(operations=operations[:100], source=str(value.get("source") or "manual")[:240])


@dataclass(frozen=True)
class WorkflowStep:
    system_id: str
    operation_id: str
    system_name: str = ""
    query: str = ""
    parameter_bindings: Dict[str, Any] = field(default_factory=dict)
    field_mapping: Dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "system_id": self.system_id,
            "operation_id": self.operation_id,
            "system_name": self.system_name,
            "query": self.query,
            "parameter_bindings": dict(self.parameter_bindings),
            "field_mapping": dict(self.field_mapping),
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "WorkflowStep":
        value = raw if isinstance(raw, dict) else {}
        system_id = str(value.get("system_id") or "").strip()
        operation_id = str(value.get("operation_id") or "").strip()
        if not system_id or not operation_id:
            raise ValueError("invalid workflow step")
        bindings = value.get("parameter_bindings")
        mapping = value.get("field_mapping")
        return cls(
            system_id=system_id[:64],
            operation_id=operation_id[:96],
            system_name=str(value.get("system_name") or "")[:100],
            query=str(value.get("query") or "")[:500],
            parameter_bindings={str(k): v for k, v in bindings.items()} if isinstance(bindings, dict) else {},
            field_mapping={str(k): str(v) for k, v in mapping.items()} if isinstance(mapping, dict) else {},
        )


@dataclass(frozen=True)
class WorkflowRecipe:
    id: str
    name: str
    skill_name: str = ""
    description: str = ""
    instructions_markdown: str = ""
    category_id: str = "business-workflow"
    steps: tuple[WorkflowStep, ...] = ()
    inputs: tuple[Dict[str, Any], ...] = ()
    output_format: str = "xlsx"
    columns: tuple[Dict[str, str], ...] = ()
    fingerprint: str = ""
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "skill_name": self.skill_name,
            "description": self.description,
            "instructions_markdown": self.instructions_markdown,
            "category_id": self.category_id,
            "steps": [item.to_dict() for item in self.steps],
            "inputs": [dict(item) for item in self.inputs],
            "output_format": self.output_format,
            "columns": [dict(item) for item in self.columns],
            "fingerprint": self.fingerprint,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: Any) -> "WorkflowRecipe":
        value = raw if isinstance(raw, dict) else {}
        recipe_id = str(value.get("id") or "").strip()
        name = str(value.get("name") or recipe_id).strip()
        if not recipe_id or not name:
            raise ValueError("invalid workflow recipe")
        steps = []
        for item in value.get("steps") or []:
            try:
                steps.append(WorkflowStep.from_dict(item))
            except ValueError:
                continue
        columns = []
        for item in value.get("columns") or []:
            if isinstance(item, dict) and item.get("key") and item.get("label"):
                columns.append({"key": str(item["key"])[:128], "label": str(item["label"])[:128]})
        inputs = []
        for item in value.get("inputs") or []:
            if not isinstance(item, dict):
                continue
            input_name = str(item.get("name") or "").strip()
            input_type = str(item.get("type") or "").strip()
            if not input_name or input_type not in {"integer", "string", "boolean", "enum"}:
                continue
            normalized = {
                "name": input_name[:64],
                "label": str(item.get("label") or input_name)[:100],
                "type": input_type,
                "required": item.get("required") is True,
            }
            for key in ("default", "minimum", "maximum", "options"):
                if key in item:
                    normalized[key] = item[key]
            inputs.append(normalized)
        return cls(
            id=recipe_id[:96],
            name=name[:120],
            skill_name=str(value.get("skill_name") or f"business-workflow-{recipe_id}")[:96],
            description=str(value.get("description") or "")[:500],
            instructions_markdown=str(value.get("instructions_markdown") or "")[:20000],
            category_id=str(value.get("category_id") or "business-workflow")[:64],
            steps=tuple(steps[:100]),
            inputs=tuple(inputs[:40]),
            output_format=str(value.get("output_format") or "xlsx")[:32],
            columns=tuple(columns[:100]),
            fingerprint=str(value.get("fingerprint") or "")[:128],
            created_at=str(value.get("created_at") or "")[:64],
            updated_at=str(value.get("updated_at") or "")[:64],
        )


@dataclass
class SystemProfile:
    id: str
    name: str
    connector_type: str
    base_url: str
    credential: CredentialRef
    status: str = "active"
    verify_tls: bool = True
    timeout_seconds: int = 20
    connector_config: Dict[str, Any] = field(default_factory=dict)
    operation_catalog: OperationCatalog = field(default_factory=OperationCatalog)
    workflow_recipes: list[WorkflowRecipe] = field(default_factory=list)

    def to_storage_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": 3,
            "id": self.id,
            "name": self.name,
            "connector_type": self.connector_type,
            "base_url": self.base_url,
            "credential": self.credential.to_dict(),
            "status": self.status,
            "verify_tls": self.verify_tls,
            "timeout_seconds": self.timeout_seconds,
            "connector_config": dict(self.connector_config),
            "operation_catalog": self.operation_catalog.to_dict(),
            "workflow_recipes": [item.to_dict() for item in self.workflow_recipes],
        }

    def to_public_dict(self, *, credential_configured: bool) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "connector_type": self.connector_type,
            "base_url": self.base_url,
            "auth_type": self.credential.auth_type,
            "status": self.status,
            "api_key_header": str(self.connector_config.get("api_key_header") or ""),
            "verify_tls": self.verify_tls,
            "timeout_seconds": self.timeout_seconds,
            "operations": [item.to_dict() for item in self.operation_catalog.operations],
            "workflow_count": len(self.workflow_recipes),
            "credential_configured": credential_configured,
        }

    @classmethod
    def from_storage_dict(
        cls,
        raw: Any,
        *,
        default_credential_provider: str,
    ) -> "SystemProfile":
        value = raw if isinstance(raw, dict) else {}
        system_id = str(value.get("id") or "").strip()
        if not system_id:
            raise ValueError("invalid system profile")
        legacy_auth_type = str(value.get("auth_type") or "none")
        credential = CredentialRef.from_dict(
            value.get("credential"),
            default_provider=default_credential_provider,
            default_auth_type=legacy_auth_type,
        )
        connector_config = value.get("connector_config")
        if not isinstance(connector_config, dict):
            connector_config = {}
        if value.get("api_key_header") and "api_key_header" not in connector_config:
            connector_config["api_key_header"] = str(value["api_key_header"])
        recipes = []
        for item in value.get("workflow_recipes") or []:
            try:
                recipes.append(WorkflowRecipe.from_dict(item))
            except ValueError:
                continue
        return cls(
            id=system_id[:64],
            name=str(value.get("name") or system_id)[:100],
            connector_type=str(value.get("connector_type") or "rest_json")[:64],
            base_url=str(value.get("base_url") or ""),
            credential=credential,
            status=(
                str(value.get("status") or "active")
                if str(value.get("status") or "active") in {"active", "provisioning"}
                else "active"
            ),
            verify_tls=value.get("verify_tls") is not False,
            timeout_seconds=max(3, min(120, int(value.get("timeout_seconds") or 20))),
            connector_config=dict(connector_config),
            operation_catalog=OperationCatalog.from_dict(
                value.get("operation_catalog"),
                legacy_operations=value.get("operations") or [],
            ),
            workflow_recipes=recipes[:100],
        )


@dataclass(frozen=True)
class DiscoveryResult:
    source: str
    catalog: OperationCatalog
    connector_config: Dict[str, Any] = field(default_factory=dict)
    report: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConnectorCallResult:
    data: Any
    count: int | None
    truncated: bool = False
    rows_path: str = ""
    response_shape: str = "rows"
    fields: tuple[str, ...] = ()
