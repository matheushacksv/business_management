"""Sale automations and their canvas API.

Under /api, GET and POST /automations list and create automations. GET, PUT
and DELETE /automations/{id} read, replace and delete. POST
/automations/{id}/duplicate creates an inactive copy. PATCH
/automations/{id}/active takes {"active": bool}. POST /automations/{id}/test
takes {"sale_id": int}, executes actions, and returns a run with test=true
even if that sale already ran the automation. GET /automations/{id}/runs returns paginated
{"count": int, "items": [...]}, latest first. GET /automation-runs/{id}
includes the steps. A null company_id means all companies (admin only).

Graph JSON matches Vue Flow:
{"nodes": [{"id": "n1", "type": "trigger|condition|wait|action",
            "position": {"x": 0, "y": 0}, "data": {}}],
 "edges": [{"id": "e1", "source": "n1", "target": "n2", "sourceHandle": null}]}
Trigger data is {"trigger": "sale_created|contract_signed"}.
Condition data is {"all": [{"field": "sale.plan", "op": "eq", "value": "..."}]}
for AND, or uses "any" for OR. Operators are eq, neq, gt, gte, lt, lte,
contains, empty, and not_empty, according to field type. Condition edges use "yes" or "no" as
sourceHandle. An unconnected branch ends there. Wait data is
{"amount": 2, "unit": "minutes|hours|days"}. Action data is
{"action": "<kind>", "params": {...}}. Targets of a node are visited in
ascending position.y. A completed node runs once even if paths join.
Inactive graphs can omit unfinished nodes, fields, and connections.

GET /automations/catalog returns triggers [{key, label}], fields
[{name, label, type}], operators by field type [{key, label}], and actions
[{key, label, params: [{key, label, type, required, options?}]}].
Text templates use the run's trigger snapshot, for example {{sale.amount}}
renders the amount in pt-BR. The catalog is the source of supported fields,
action kinds and parameter definitions. The system.whatsapp destination is
"customer" for the sale's contact or a fixed phone number.
GET /automations/pipedrive/stages returns [{id, name, stages: [{id, name}]}]
grouped by pipeline. The sibling deal-fields, activity-types, and users
endpoints return [{key, name, field_type, options}], [{key, name}], and
[{id, name}], respectively.
"""
