# Domain Route Package HTTP API Design

## Goal

Add a minimal HTTP API surface for the `domain_route_packages` table so operators can create, review, activate, rollback, reload, and list route packages through `/api/route-packages`.

## Scope

Six endpoints:

1. `GET /api/route-packages` — list all route package rows
2. `POST /api/route-packages` — create a new draft route package
3. `POST /api/route-packages/{id}/review` — mark a draft as reviewed
4. `POST /api/route-packages/{id}/activate` — activate a reviewed package, deactivating prior active for same domain
5. `POST /api/route-packages/{id}/rollback` — re-activate a previous reviewed/disabled package
6. `POST /api/route-packages/reload` — reload the in-memory registry from active rows

## Endpoint Details

### GET /api/route-packages

Returns all rows from `domain_route_packages` ordered by apex_domain_id, version desc.

Response:
```json
{
  "items": [
    {
      "id": 1,
      "apex_domain_id": 3,
      "folder_id": 1,
      "status": "active",
      "version": 1,
      "reviewed_at": "...",
      "enabled_at": "...",
      "created_at": "..."
    }
  ]
}
```

### POST /api/route-packages

Create a new draft row.

Request body:
```json
{
  "apex_domain_id": 3,
  "folder_id": 1
}
```

Version is auto-incremented from the latest existing row for that apex_domain_id.

Response: the created row with status `draft`.

### POST /api/route-packages/{id}/review

Transition a `draft` row to `reviewed`.

Request body (optional):
```json
{
  "review_note": "folder structure looks good"
}
```

Response: the updated row with status `reviewed`.

### POST /api/route-packages/{id}/activate

Transition a `reviewed` row to `active`. Deactivates any prior active row for the same apex_domain_id.

Response: the updated row with status `active`.

### POST /api/route-packages/{id}/rollback

Re-activate a previous `reviewed` or `disabled` row for its apex_domain_id. Deactivates the current active row.

Response: the updated row with status `active`.

### POST /api/route-packages/reload

Reload the in-memory `_route_registry` from the database. No request body.

Response:
```json
{
  "status": "reloaded",
  "active_count": 5
}
```

## Non-goals

- No authentication/authorization in this phase
- No automatic reload trigger after activation (operator calls reload explicitly)
- No bulk operations
- No deletion endpoint
