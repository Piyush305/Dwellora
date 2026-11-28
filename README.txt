DWELLORA - run on localhost
===========================

WEBSITE (demo, no install needed)
  Windows  : double-click start-website.bat, then open http://localhost:8000
  Mac/Linux: run  sh start-website.sh , then open http://localhost:8000
  No Python? Just double-click website/index.html to open it in your browser.

Demo logins (live demo section on the page)
  Admin    : ID dwellora-admin   Password Dwellora@2026
  Worker   : ID ravi, meera, sunil, deepak, farhan or sneha   Password Worker@2026
  Customers: use Sign up on the page (demo only, any password of 8+ characters).

Notes
  - Everything on the page runs in your browser and is saved only in that browser.
    Use "Reset demo" in the live demo section to restore the sample data.
  - Fonts load from Google Fonts when you are online; the page still works offline.
  - The invoice PDF downloads to your Downloads folder.

BACKEND (optional, not connected to the page yet)
  See backend/README.md. Needs Python 3.10+, PostgreSQL and the packages in
  backend/requirements.txt. Set JWT_SECRET, DATABASE_URL, ADMIN_EMAIL, ADMIN_PASSWORD, then run:
    uvicorn app:app --reload --port 8001
  API docs: http://localhost:8001/docs
