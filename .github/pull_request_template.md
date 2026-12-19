## Pull Request Summary
- Why this change exists:
- How it was tested:
- Guideline sections touched:

## Backend Engineering Checklist (v1.1)
Mark each line `[x]` (or `N/A — reason`):

- [ ] **1. Layering:** New business rules live in `app/managers/` (services); routers validate and delegate.
- [ ] **2. Validation:** Every write uses a Pydantic schema; price/role/status never accepted from client body.
- [ ] **3. Pagination & Contract:** Lists are paginated in SQL (`page_size <= 100`) and match existing API schema conventions.
- [ ] **4. Boot Guards:** Production startup rejects weak secrets, static OTP, `CORS *`, empty `STRIPE_WEBHOOK_SECRET`, and non-TLS DB/Redis.
- [ ] **5. Auth & Tokens:** Access/refresh tokens are distinct, algorithm pinned (`HS256`), logout/block/`token_version` checked on HTTP & WebSocket.
- [ ] **6. OTP & Rate Limits:** OTPs verified timing-safely against DB records; auth/upload/assistant rate limits enforced.
- [ ] **7. Ownership:** User-owned reads/writes filter by JWT `principal.user_id`; admin routes declare required RBAC permissions.
- [ ] **8. DTO Hygiene:** Response schemas exclude passwords, OTP hashes, tokens, and other users' PII.
- [ ] **9. Payments & Webhooks:** Server owns prices/statuses; webhooks verify raw signature, amount, and unique `stripe_event_id`.
- [ ] **10. Pending Checkout:** Unpaid/pending checkouts never grant paid access or refunds.
- [ ] **11. Files & Redirects:** Uploads enforce magic bytes, MIME, and byte limits; redirect URLs validate against allowed hosts.
- [ ] **12. Migrations:** Alembic migrations match SQLAlchemy models with FK `ON DELETE RESTRICT` and unique/check constraints.
- [ ] **13. Concurrency:** Money, stock, and bookings use conditional updates or `SELECT ... FOR UPDATE`; external HTTP calls stay outside DB transactions.
- [ ] **14. Errors & Logs:** Exceptions flow through unified JSON handlers with `X-Request-ID`; logs contain zero secrets/PII; `/health/ready` leaks no driver text.
- [ ] **15. Regression Tests:** Changed payment or access paths have tests that fail if the fix is removed, and CI passes.
- [ ] **16. Release Branch:** Deployed commit matches the reviewed branch/PR commit.
