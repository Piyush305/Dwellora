# Dwellora backend (FastAPI + PostgreSQL)

Model: Dwellora employs its own workers. Customers sign up, request bookings with a full address,
and the Dwellora admin assigns one of its workers in the same city. There is no outside provider signup.

    pip install -r requirements.txt
    export JWT_SECRET=$(openssl rand -hex 32)
    export DATABASE_URL=postgresql+psycopg://USER:PASS@localhost/dwellora
    export ADMIN_EMAIL=admin@yourdomain ADMIN_PASSWORD='choose-a-strong-one'
    uvicorn app:app --reload      # docs at /docs

## Endpoints
- POST /api/auth/register, /api/auth/login (customers; admin and workers are created by Dwellora)
- POST /api/quote: price preview (daily rate x days, 5% bundle discount, 18% GST)
- POST /api/bookings: needs address_line, optional landmark, 6-digit pincode
- Admin: POST/GET /api/admin/workers, GET /api/admin/bookings, POST /api/admin/bookings/{id}/assign, GET /api/admin/tickets
- Worker: GET /api/bookings (own), POST /api/bookings/{id}/status
- Reviews: GET /api/reviews (public), POST /api/reviews (customers with a completed visit)
- Invoice: GET /api/bookings/{id}/invoice.pdf (customer, after payment)
- Support: POST /api/support, GET /api/support, POST /api/support/{id}/reply (customer); admin lists, replies to and resolves tickets under /api/admin/tickets

## Lifecycle
requested -> (admin assigns a worker in the same city) confirmed -> in_progress -> completed.
Workers see the customer's address only after they are assigned.

## Note
The schema changed (workers, address fields, reviews). Use a fresh database, or add Alembic migrations, before running this on an existing one.

## Before real use
Razorpay orders and webhook verification, emailed invites instead of temporary passwords, rate limiting,
Alembic migrations, tests, HTTPS, legal review (PSARA for guards).
