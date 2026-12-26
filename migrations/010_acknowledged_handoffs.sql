-- Keep customer-requested handoffs actionable after non-booking outcomes.
CREATE OR REPLACE VIEW desk_cases AS
SELECT c.id, c.tenant_id, c.shipment_id, c.incident_id, c.language, c.owner_name,
       i.brand, i.reason_code, i.attempt_no, i.attempted_at, i.ingested_at, i.historical, c.is_evaluation,
       a.kind AS action_kind, a.status AS action_status,
       CASE
           WHEN p.opted_out THEN 'suppressed'
           WHEN s.active_incident_id IS DISTINCT FROM c.incident_id THEN 'superseded'
           WHEN a.status = 'acknowledged' AND dr.status = 'pending' THEN 'resolved_with_desk_request'
           WHEN a.status = 'acknowledged' AND c.handoff AND a.kind IN ('address_update', 'prepaid', 'rto')
               THEN CASE WHEN c.owner_name IS NULL THEN 'handoff' ELSE 'human' END
           WHEN a.status = 'acknowledged' THEN 'resolved'
           WHEN a.status IN ('queued', 'dispatching', 'reconcile') THEN 'write_pending'
           WHEN c.owner_name IS NOT NULL THEN 'human'
           WHEN c.handoff THEN 'handoff'
           WHEN c.awaiting_confirmation THEN 'awaiting_confirmation'
           ELSE 'open'
       END AS status,
       dr.id AS desk_request_id,
       dr.request_revision,
       dr.original_slot,
       dr.original_date,
       dr.requested_slot,
       dr.requested_date,
       dr.request_timestamp,
       dr.review_kind,
       dr.priority AS request_priority,
       dr.owner_name AS request_owner,
       dr.status AS request_status,
       dr.outcome,
       dr.evidence,
       dr.updated_slot,
       dr.updated_date
FROM conversations c
JOIN ndr_incidents i ON i.id = c.incident_id
JOIN ndr_shipments s ON s.id = c.shipment_id
LEFT JOIN contact_preferences p ON p.tenant_id = c.tenant_id AND p.contact_digest = c.contact_digest
LEFT JOIN tms_actions a ON a.id = c.action_id
LEFT JOIN desk_requests dr ON dr.tenant_id = c.tenant_id
    AND dr.incident_id = c.incident_id AND dr.status = 'pending';
