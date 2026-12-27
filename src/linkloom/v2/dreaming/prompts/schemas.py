"""JSON schemas for structured Dreaming output.

Every property is listed in ``required`` and optional values are nullable, so
the schemas also satisfy strict structured-output backends. The parser in
``extract`` still tolerates absent optional keys.
"""

KINDS = ("profile", "preference", "project_state", "code_decision", "idea", "fact")
EPISTEMIC_STATUSES = (
    "idea",
    "confirmed_decision",
    "implementation_observation",
    "unverified",
)
CLASSIFICATIONS = ("SUPERSEDE", "COEXIST", "DISCARD", "ADD")

_NULLABLE_STRING = {"type": ["string", "null"]}

CANDIDATE_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["candidates", "conflicts"],
    "properties": {
        "candidates": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "text",
                    "kind",
                    "epistemic_status",
                    "subject",
                    "predicate",
                    "object",
                    "time_expression",
                    "evidence_episode_ids",
                    "classification",
                    "discard_reason",
                ],
                "properties": {
                    "text": {"type": "string", "minLength": 1},
                    "kind": {"type": "string", "enum": list(KINDS)},
                    "epistemic_status": {
                        "type": "string",
                        "enum": list(EPISTEMIC_STATUSES),
                    },
                    "subject": {"type": "string", "minLength": 1},
                    "predicate": {"type": "string", "minLength": 1},
                    "object": {"type": "string", "minLength": 1},
                    "time_expression": _NULLABLE_STRING,
                    "evidence_episode_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": 1,
                    },
                    "classification": {
                        "type": ["string", "null"],
                        "enum": [*CLASSIFICATIONS, None],
                    },
                    "discard_reason": _NULLABLE_STRING,
                },
            },
        },
        "conflicts": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "candidate_index",
                    "existing_node_id",
                    "classification",
                    "reason",
                ],
                "properties": {
                    "candidate_index": {"type": "integer", "minimum": 0},
                    "existing_node_id": {"type": "string"},
                    "classification": {"type": "string", "enum": list(CLASSIFICATIONS)},
                    "reason": _NULLABLE_STRING,
                },
            },
        },
    },
}

NORMALIZE_SCHEMA: dict = {
    "type": "object",
    "additionalProperties": False,
    "required": ["normalizations"],
    "properties": {
        "normalizations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["candidate_index", "valid_from", "valid_to"],
                "properties": {
                    "candidate_index": {"type": "integer", "minimum": 0},
                    "valid_from": _NULLABLE_STRING,
                    "valid_to": _NULLABLE_STRING,
                },
            },
        }
    },
}
