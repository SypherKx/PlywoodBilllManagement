# Plywood Bill & Profit Management System

A role-based, ERP-grade Bill & Profit Tracking web application designed for plywood and hardware showroom owners in India. Built with **Django**, **HTMX**, and **Tailwind CSS**.

---

## 🚀 Key Features

1. **Digital PDF Parsing & Ingestion**:
   - Parses multi-page, multi-bill invoice PDFs using `pdfplumber` and `pypdfium2`.
   - Extracts customer name, GSTIN, invoice number, date, items, dual units (Pcs / Sq Ft / Sq Mtr), freight, round-off, and CGST/SGST taxes.
   - Built-in multi-page caching and threading lock to ensure stable preview rendering.

2. **Role-Based Workflow (Employee vs. Master Admin)**:
   - **Employee Role**:
     - Uploads invoice PDFs.
     - Enters Cost Price (CP) per item with a live side-by-side source PDF preview.
     - Zero profit / margin visibility (clean operational privacy).
   - **Master Admin Role**:
     - Single Bill vs. Whole Batch review modes with customer-specific filtering.
     - Inspects parsed lines, validation warnings, tax totals, and entered cost prices.
     - "Mark as Verified" option to override warnings and approve bills cleanly.
     - Full item-wise and bill-wise profit breakdown with margin percentages.

3. **Report Hub & PDF Statements**:
   - **PDF Profit Statement (`/report/`)**: Dedicated end-of-flow statement for the specific uploaded bill/customer.
   - **Central Reports Hub (`/reports/`)**: Day reports, monthly aggregations, and customer/category breakdowns.
   - **ERP-Grade Excel Export (`.xlsx`)**: Professional formatted export with formulas and summary totals via `openpyxl`.

---

## 🛠️ Tech Stack

- **Backend**: Python 3.12+, Django 5+
- **Frontend**: Django Templates, Tailwind CSS (CDN), HTMX
- **PDF Processing**: `pdfplumber`, `pypdfium2`
- **Spreadsheet Generation**: `openpyxl`
- **Database**: SQLite (default for development), PostgreSQL-ready with `dj-database-url`

---

## 📦 Setup & Installation

1. **Clone the repository**:
   ```bash
   git clone https://github.com/SypherKx/PlywoodBilllManagement.git
   cd PlywoodBilllManagement
   ```

2. **Create and activate a virtual environment**:
   ```bash
   python -m venv .venv
   # Windows:
   .\.venv\Scripts\activate
   # Linux / macOS:
   source .venv/bin/activate
   ```

3. **Install dependencies**:
   ```bash
   pip install -r requirements.txt
   ```

4. **Run migrations**:
   ```bash
   python manage.py migrate
   ```

5. **Create / Initialize default users**:
   ```bash
   python manage.py runserver
   ```
   Or visit `/setup/` to initialize default accounts if starting clean.
   Default credentials:
   - **Master Admin**: `admin@gmail.com` / `Admin@1234`
   - **Employee**: `employee1` / `Staff@1234`

6. **Run tests**:
   ```bash
   pytest -v
   ```

---

## ☁️ Production & Supabase Setup

This project is pre-configured for **Supabase PostgreSQL** and **Supabase Storage**:

1. **Create `.env`** from `.env.example`:
   ```bash
   cp .env.example .env
   ```
2. **Database (`DATABASE_URL`)**:
   - In Supabase Dashboard -> **Project Settings** -> **Database**, copy the Connection String (URI).
   - Both Direct (`5432`) and Transaction Pooler (`6543`) URLs are automatically supported (`sslmode=require` and `DISABLE_SERVER_SIDE_CURSORS` are configured automatically).
3. **PDF Cloud Storage (Optional but recommended for cloud servers)**:
   - In Supabase Dashboard -> **Storage**, create a private bucket named `showroom-pdfs`.
   - Add `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and `SUPABASE_STORAGE_BUCKET=showroom-pdfs` to `.env`.
   - Uploaded PDFs are automatically synced to Supabase Storage and cached locally on demand.
4. **Migrate & Run**:
   ```bash
   python manage.py migrate
   ```

