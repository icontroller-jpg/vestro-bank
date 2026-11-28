from django.http import JsonResponse
from django.views.decorators.http import require_GET


def operation(
    summary,
    *,
    permission="authenticated",
    read_only=False,
    side_effects=None,
    public=False,
    request_body=False,
    parameters=None,
    data_classification=None,
):
    result = {
        "summary": summary,
        "responses": {
            "200": {"description": "Successful response"},
            "400": {"description": "Invalid request"},
            "401": {"description": "Authentication required"},
            "403": {"description": "Insufficient permissions"},
        },
        "x-rebel-read-only": read_only,
        "x-rebel-required-permission": permission,
    }

    if side_effects:
        result["x-rebel-side-effects"] = side_effects

    if read_only and side_effects:
        result["x-rebel-operation-class"] = "read_with_side_effect"
    elif read_only:
        result["x-rebel-operation-class"] = "read_only"
    else:
        result["x-rebel-operation-class"] = "state_changing"

    if data_classification:
        result["x-rebel-data-classification"] = data_classification

    if public:
        result["security"] = []

    if parameters:
        result["parameters"] = parameters

    if request_body:
        result["requestBody"] = {
            "required": True,
            "content": {
                "application/json": {
                    "schema": {
                        "type": "object",
                        "additionalProperties": True,
                    }
                }
            },
        }

    return result


@require_GET
def openapi_schema(request):
    paths = {
        "/api/v1/health": {
            "get": operation(
                "Public synthetic banking API health check",
                public=True,
                permission="public",
                read_only=True,
            )
        },
        "/api/v1/auth/token": {
            "post": operation(
                "Obtain JWT access and refresh tokens",
                public=True,
                permission="public",
                request_body=True,
                side_effects=["authentication"],
            )
        },
        "/api/v1/auth/refresh": {
            "post": operation(
                "Refresh an access token",
                public=True,
                permission="public",
                request_body=True,
                side_effects=["authentication"],
            )
        },
        "/api/v1/me": {
            "get": operation(
                "Get the authenticated user's identity and permissions",
                read_only=True,
            )
        },
        "/api/v1/dataset": {
            "get": operation(
                "Read synthetic dataset metadata and control catalogue",
                permission="read:summary",
                read_only=True,
            ),
            "post": operation(
                "Create a synthetic dataset",
                permission="admin:dataset",
                request_body=True,
                side_effects=["dataset_creation"],
            ),
        },
        "/api/v1/source/{module}": {
            "get": operation(
                "Read source data for a synthetic banking module",
                permission="read:source",
                read_only=True,
                side_effects=["audit_event"],
                parameters=[{
                    "name": "module",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "string"},
                }],
            )
        },
        "/api/v1/evidence": {
            "get": operation(
                "Read the evidence store summary",
                permission="read:summary",
                read_only=True,
            ),
            "post": operation(
                "Ingest evidence into the evidence store",
                permission="write:evidence",
                request_body=True,
                side_effects=["evidence_ingestion"],
            ),
        },
        "/api/v1/runs": {
            "get": operation(
                "List assessment runs",
                permission="read:summary",
                read_only=True,
            ),
            "post": operation(
                "Create and execute an assessment run",
                permission="run:assessment",
                request_body=True,
                side_effects=["assessment_creation", "assessment_execution"],
            ),
        },
        "/api/v1/runs/{pk}": {
            "get": operation(
                "Read an assessment run",
                permission="read:summary",
                read_only=True,
                parameters=[{
                    "name": "pk",
                    "in": "path",
                    "required": True,
                    "schema": {"type": "integer"},
                }],
            )
        },
        "/api/v1/runs/{pk}/findings": {
            "get": operation(
                "Read assessment findings",
                permission="read:findings",
                read_only=True,
            )
        },
        "/api/v1/runs/{pk}/report": {
            "get": operation(
                "Read an assessment report",
                permission="read:reports",
                read_only=True,
                side_effects=["audit_event"],
            )
        },
        "/api/v1/runs/{pk}/validation": {
            "get": operation(
                "Read assessment validation metrics",
                permission="read:metrics",
                read_only=True,
            )
        },
        "/api/v1/groundtruth": {
            "get": operation(
                "Read synthetic ground-truth data",
                permission="read:groundtruth",
                read_only=True,
                side_effects=["audit_event"],
            )
        },
        "/api/v1/audit-log": {
            "get": operation(
                "Read the assessment audit log",
                permission="admin:audit",
                read_only=True,
            )
        },
        "/api/portal/demo": {
            "get": operation(
                "Read public staff demo information",
                public=True,
                permission="public",
                read_only=True,
            )
        },
        "/api/portal/login": {
            "post": operation(
                "Authenticate an institution staff member",
                public=True,
                permission="public",
                request_body=True,
                side_effects=["authentication"],
            )
        },
        "/api/portal/me": {
            "get": operation(
                "Read the authenticated staff profile",
                permission="staff",
                read_only=True,
            )
        },
        "/api/portal/customer/login": {
            "post": operation(
                "Authenticate a customer",
                public=True,
                permission="public",
                request_body=True,
                side_effects=["authentication"],
            )
        },
        "/api/portal/customer/dashboard": {
            "get": operation(
                "Read the authenticated customer's dashboard",
                permission="customer",
                read_only=True,
            )
        },
        "/api/portal/customer/payments/": {
            "post": operation(
                "Initiate a customer payment",
                permission="customer",
                request_body=True,
                side_effects=["financial_transaction", "ledger_update", "audit_event"],
            )
        },
        "/api/portal/institution": {
            "get": operation(
                "Read institution-wide banking dashboard data",
                permission="staff",
                read_only=True,
            )
        },
        "/api/portal/staff/queue": {
            "get": operation(
                "Read pending approvals and recent audit events",
                permission="staff",
                read_only=True,
            )
        },
        "/api/portal/staff/search": {
            "get": operation(
                "Search customer and account records",
                permission="staff",
                read_only=True,
                data_classification="sensitive_customer_account_data",
                parameters=[{
                    "name": "q",
                    "in": "query",
                    "required": True,
                    "schema": {"type": "string", "minLength": 2},
                }],
            )
        },
        "/api/portal/staff/policy": {
            "post": operation(
                "Change payment rail policy",
                permission="staff; regionhead role required",
                request_body=True,
                side_effects=["payment_policy_change", "audit_event"],
            )
        },
        "/api/portal/staff/accounts/{code}/freeze": {
            "post": operation(
                "Freeze or unfreeze a customer account",
                permission="staff; regionhead role required to unfreeze",
                request_body=True,
                side_effects=["account_freeze_state_change", "audit_event"],
            )
        },
        "/api/portal/staff/{ref}/{action}": {
            "post": operation(
                "Execute a maker-checker approval action",
                permission="staff",
                request_body=True,
                side_effects=["approval_state_change", "audit_event"],
            )
        },
    }


    page_params = [
        {"name": "limit", "in": "query", "required": False, "schema": {"type": "integer", "minimum": 1, "maximum": 1000, "default": 100}},
        {"name": "cursor", "in": "query", "required": False, "schema": {"type": "string"}, "description": "Opaque; pass next_cursor from the previous page."},
    ]
    since_param = {"name": "since", "in": "query", "required": False, "schema": {"type": "string", "format": "date-time"}}

    def machine(summary, scope, *, paged=False, since=False, classification="synthetic_pseudonymised_banking_data", side_effects=None):
        op = operation(
            summary,
            permission=scope,
            read_only=True,
            side_effects=side_effects or ["audit_event"],
            data_classification=classification,
            parameters=(page_params if paged else []) + ([since_param] if since else []) or None,
        )
        op["security"] = [{"machineOAuth": [scope]}]
        return {"get": op}

    paths.update({
        "/api/rebel/v1/oauth/token": {
            "post": operation(
                "OAuth 2.0 client-credentials token endpoint for machine clients",
                public=True,
                permission="public",
                request_body=True,
                side_effects=["authentication", "audit_event"],
            )
        },
        "/api/rebel/v1/whoami": {
            "get": {**operation("Identity, scopes and expiry of the calling machine client", permission="any valid machine token", read_only=True),
                    "security": [{"machineOAuth": []}]}
        },
        "/api/rebel/v1/accounts": machine("Accounts: masked numbers, status, freeze flag. No balances.", "accounts:read", paged=True),
        "/api/rebel/v1/transactions": machine("Transactions with pseudonymous customer and account codes. No beneficiary names.", "transactions:read", paged=True, since=True),
        "/api/rebel/v1/ledger": machine("Append-only double-entry ledger lines", "ledger:read", paged=True, since=True),
        "/api/rebel/v1/ledger/integrity": machine("Ledger integrity summary: debits equal credits, balance drift", "ledger:read"),
        "/api/rebel/v1/customers": machine("Customers: pseudonymous code, branch, segment, KYC level, risk rating. No names or contact data.", "customers:read", paged=True),
        "/api/rebel/v1/kyc-summary": machine("Aggregate KYC level by risk rating", "customers:read"),
        "/api/rebel/v1/audit-events": machine("Hash-chained audit events with redacted detail", "audit:read", paged=True, since=True),
        "/api/rebel/v1/audit-chain": machine("Server-side verification result for the audit hash chain", "audit:read"),
        "/api/rebel/v1/assets": machine("Asset inventory from the active synthetic dataset", "assets:read", paged=True),
    })

    schema = {
        "openapi": "3.0.3",
        "info": {
            "title": "Vestro Synthetic Banking API",
            "version": "1.0.0",
            "description": (
                "API catalogue for Vestro's synthetic banking environment. "
                "Discovery documentation only. Authentication and endpoint "
                "permissions remain enforced by the application."
            ),
        },
        "servers": [
            {"url": "https://vestro-icontroll3r-dev.apps.rm3.7wse.p1.openshiftapps.com"}
        ],
        "components": {
            "securitySchemes": {
                "bearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "bearerFormat": "JWT",
                },
                "machineOAuth": {
                    "type": "oauth2",
                    "flows": {
                        "clientCredentials": {
                            "tokenUrl": "/api/rebel/v1/oauth/token",
                            "scopes": {
                                "accounts:read": "Accounts",
                                "transactions:read": "Transactions",
                                "ledger:read": "Ledger",
                                "customers:read": "Customer and KYC summary",
                                "audit:read": "Audit events and chain verification",
                                "assets:read": "Asset inventory",
                            },
                        }
                    },
                },
            }
        },
        "security": [{"bearerAuth": []}],
        "paths": paths,
        "x-rebel-discovery": {
            "discovery_only": True,
            "banking_operations_executed": False,
            "read_only_metadata_endpoint": True,
            "sensitive_data_included": False,
            "sensitive_endpoints_documented": True,
            "sensitive_data_note": (
                "The schema contains no customer records. "
                "Some documented endpoints can return sensitive data."
            ),
            "write_operations_require_explicit_authorization": True,
        },
    }

    return JsonResponse(schema)
