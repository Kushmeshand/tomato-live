"""Background workers package.

Prompt 1 establishes this module boundary. Prompt 2+ will add:
- Transactional outbox publisher worker
- Payment reconciliation / timeout worker
- Rider dispatch & heartbeat expiry worker
"""
