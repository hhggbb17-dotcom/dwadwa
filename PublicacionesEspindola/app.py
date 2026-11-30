from __future__ import annotations

import json
import io
import sqlite3
import threading
import webbrowser
import zipfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Iterator

from flask import Flask, jsonify, render_template, request, send_file
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "sadyv.db"
JSON_SOURCE = DATA_DIR / "store.json"
LEGACY_DB_PATH = DATA_DIR / "legacy.db"
COMPANY_IMAGE_PATH = DATA_DIR / "company_image"
LEGACY_REQUIRED_TABLES = {"FACTVENT", "CUENXCOBR", "CAJAREGI"}

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 30 * 1024 * 1024


@contextmanager
def connection() -> Iterator[sqlite3.Connection]:
    db = sqlite3.connect(DB_PATH)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


@contextmanager
def legacy_connection() -> Iterator[sqlite3.Connection]:
    path = find_legacy_database()
    if path is None:
        raise FileNotFoundError("No se encontró el historial del sistema anterior")
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


def find_legacy_database() -> Path | None:
    """Encuentra el historial aunque se haya subido en una carpeta común del proyecto."""
    default_path = BASE_DIR / "data" / "legacy.db"
    candidates = (LEGACY_DB_PATH,) if LEGACY_DB_PATH != default_path else (
        LEGACY_DB_PATH, DATA_DIR / "historial.db", BASE_DIR / "legacy.db", BASE_DIR / "historial.db",
        BASE_DIR.parent / "legacy.db", BASE_DIR.parent / "historial.db",
        BASE_DIR.parent.parent / "legacy.db", DB_PATH,
    )
    visited: set[Path] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
            if resolved in visited or not resolved.is_file():
                continue
            visited.add(resolved)
            with sqlite3.connect(resolved) as database:
                placeholders = ",".join("?" for _ in LEGACY_REQUIRED_TABLES)
                rows = database.execute(
                    f"SELECT name FROM sqlite_master WHERE type='table' AND name IN ({placeholders})",
                    tuple(LEGACY_REQUIRED_TABLES),
                ).fetchall()
            if {row[0] for row in rows} == LEGACY_REQUIRED_TABLES:
                return resolved
        except (OSError, sqlite3.Error):
            continue
    return None


def initialize_database() -> None:
    DATA_DIR.mkdir(exist_ok=True)
    with connection() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
              id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE, name TEXT NOT NULL,
              rfc TEXT DEFAULT '', phone TEXT DEFAULT '', email TEXT DEFAULT '',
              address TEXT DEFAULT '', city TEXT DEFAULT '', credit_limit REAL DEFAULT 0,
              balance REAL DEFAULT 0, discount REAL DEFAULT 0, active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS suppliers (
              id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE, name TEXT NOT NULL,
              rfc TEXT DEFAULT '', phone TEXT DEFAULT '', email TEXT DEFAULT '',
              address TEXT DEFAULT '', balance REAL DEFAULT 0, active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS publications (
              id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT UNIQUE, title TEXT NOT NULL,
              supplier_id INTEGER, barcode TEXT DEFAULT '', tax REAL DEFAULT 0,
              monitored INTEGER DEFAULT 0, active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS editions (
              id INTEGER PRIMARY KEY AUTOINCREMENT, publication_id INTEGER NOT NULL,
              number TEXT DEFAULT '', name TEXT DEFAULT '', barcode TEXT DEFAULT '',
              arrival_date TEXT DEFAULT '', return_deadline TEXT DEFAULT '',
              price REAL DEFAULT 0, stock REAL DEFAULT 0, reserved REAL DEFAULT 0,
              active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS operations (
              id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, folio TEXT NOT NULL,
              operation_date TEXT NOT NULL, party_code TEXT DEFAULT '', party_name TEXT DEFAULT '',
              total REAL DEFAULT 0, notes TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS documents (
              id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, folio TEXT NOT NULL,
              document_date TEXT NOT NULL, party_code TEXT DEFAULT '', party_name TEXT DEFAULT '',
              sale_type TEXT DEFAULT '', source_store TEXT DEFAULT '', destination_store TEXT DEFAULT '',
              subtotal REAL DEFAULT 0, discount REAL DEFAULT 0, tax REAL DEFAULT 0, total REAL DEFAULT 0,
              status INTEGER DEFAULT 1, notes TEXT DEFAULT '', created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS document_items (
              id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL,
              edition_id INTEGER NOT NULL, publication_code TEXT NOT NULL, edition_number TEXT DEFAULT '',
              title TEXT DEFAULT '', quantity INTEGER NOT NULL, price REAL DEFAULT 0,
              discount REAL DEFAULT 0, tax REAL DEFAULT 0, amount REAL DEFAULT 0,
              FOREIGN KEY(document_id) REFERENCES documents(id),
              FOREIGN KEY(edition_id) REFERENCES editions(id)
            );
            CREATE TABLE IF NOT EXISTS accounts_receivable (
              id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL, account_type INTEGER NOT NULL,
              document_id INTEGER, charge REAL DEFAULT 0, payment REAL DEFAULT 0,
              entry_date TEXT NOT NULL, reference TEXT DEFAULT '', status INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS accounts_payable (
              id INTEGER PRIMARY KEY AUTOINCREMENT, supplier_id INTEGER NOT NULL, account_type INTEGER NOT NULL,
              document_id INTEGER, amount REAL DEFAULT 0, balance REAL DEFAULT 0,
              entry_date TEXT NOT NULL, reference TEXT DEFAULT '', status INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS stock_ledger (
              id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL, edition_id INTEGER NOT NULL,
              store TEXT NOT NULL, quantity INTEGER NOT NULL, movement TEXT NOT NULL,
              entry_date TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS stock_lots (
              id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER,
              edition_id INTEGER NOT NULL, supplier_id INTEGER,
              lot_code TEXT NOT NULL, received_quantity INTEGER DEFAULT 0,
              available_quantity INTEGER DEFAULT 0, received_date TEXT NOT NULL,
              FOREIGN KEY(document_id) REFERENCES documents(id),
              FOREIGN KEY(edition_id) REFERENCES editions(id),
              FOREIGN KEY(supplier_id) REFERENCES suppliers(id)
            );
            CREATE TABLE IF NOT EXISTS stock_lot_usage (
              id INTEGER PRIMARY KEY AUTOINCREMENT, item_id INTEGER NOT NULL,
              lot_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
              restored_quantity INTEGER DEFAULT 0,
              FOREIGN KEY(item_id) REFERENCES document_items(id),
              FOREIGN KEY(lot_id) REFERENCES stock_lots(id)
            );
            CREATE TABLE IF NOT EXISTS priorities (code TEXT PRIMARY KEY, percentage REAL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS customer_groups (
              id INTEGER PRIMARY KEY, name TEXT NOT NULL, accumulated REAL DEFAULT 0, active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS routes (
              id INTEGER PRIMARY KEY, name TEXT NOT NULL, employee_id INTEGER,
              notes TEXT DEFAULT '', active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS employees (
              id INTEGER PRIMARY KEY, name TEXT NOT NULL, position TEXT DEFAULT '', area TEXT DEFAULT '', active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS account_types (
              id INTEGER PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL, active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS movement_types (
              id INTEGER PRIMARY KEY, concept TEXT NOT NULL, kind TEXT NOT NULL, active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS packages (
              id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, publication_id INTEGER NOT NULL,
              quantity INTEGER DEFAULT 0, distribution_date TEXT DEFAULT '', active INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS orders (
              id INTEGER PRIMARY KEY, customer_id INTEGER NOT NULL, order_date TEXT NOT NULL,
              purchase_id INTEGER, status INTEGER DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS order_items (
              id INTEGER PRIMARY KEY, order_id INTEGER NOT NULL, publication_id INTEGER NOT NULL,
              edition_id INTEGER NOT NULL, quantity INTEGER DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS cash_register (
              id INTEGER PRIMARY KEY, employee_id INTEGER, customer_id INTEGER,
              charged REAL DEFAULT 0, cash REAL DEFAULT 0, change_amount REAL DEFAULT 0,
              withdrawal REAL DEFAULT 0, status INTEGER DEFAULT 1, entry_date TEXT, notes TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS cash_details (
              id INTEGER PRIMARY KEY, cash_id INTEGER NOT NULL, movement_id INTEGER,
              amount REAL DEFAULT 0, movement_type INTEGER
            );
            CREATE TABLE IF NOT EXISTS legacy_cancellations (
              id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL, folio TEXT NOT NULL,
              canceled_at TEXT NOT NULL, reason TEXT DEFAULT '', UNIQUE(category,folio)
            );
            CREATE TABLE IF NOT EXISTS item_cancellations (
              id INTEGER PRIMARY KEY AUTOINCREMENT, document_id INTEGER NOT NULL,
              item_id INTEGER NOT NULL, quantity INTEGER NOT NULL,
              subtotal REAL DEFAULT 0, discount REAL DEFAULT 0, tax REAL DEFAULT 0,
              total REAL DEFAULT 0, reason TEXT NOT NULL, canceled_at TEXT NOT NULL,
              FOREIGN KEY(document_id) REFERENCES documents(id),
              FOREIGN KEY(item_id) REFERENCES document_items(id)
            );
            CREATE TABLE IF NOT EXISTS settings (
              key TEXT PRIMARY KEY, value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS folio_sequences (
              kind TEXT PRIMARY KEY, current_value INTEGER NOT NULL DEFAULT 0
            );
            """
        )
        db.executemany("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", [
            ("company_name", "Mi Distribuidora"),
            ("system_name", "Gestión de Publicaciones"),
            ("currency", "MXN"),
            ("accent_color", "#2563eb"),
            ("company_image", ""),
        ])
        edition_columns = {row[1] for row in db.execute("PRAGMA table_info(editions)")}
        if "stock_returns" not in edition_columns:
            db.execute("ALTER TABLE editions ADD COLUMN stock_returns REAL DEFAULT 0")
        migrations = {
            "customers": {
                "priority": "TEXT DEFAULT ''", "group_id": "INTEGER", "legal_name": "TEXT DEFAULT ''",
                "postal_code": "TEXT DEFAULT ''", "state": "TEXT DEFAULT ''", "fax": "TEXT DEFAULT ''",
                "classification": "TEXT DEFAULT ''", "zone": "TEXT DEFAULT ''", "payment_condition": "TEXT DEFAULT ''",
                "payment_term": "INTEGER DEFAULT 0", "first_payment_day": "TEXT DEFAULT ''",
                "second_payment_day": "TEXT DEFAULT ''", "buyer": "TEXT DEFAULT ''", "payer": "TEXT DEFAULT ''",
                "representative": "TEXT DEFAULT ''", "return_percentage": "REAL DEFAULT 100",
                "route_id": "INTEGER", "distribution_order": "INTEGER DEFAULT 1"
            },
            "suppliers": {
                "legal_name": "TEXT DEFAULT ''", "city": "TEXT DEFAULT ''", "state": "TEXT DEFAULT ''",
                "postal_code": "TEXT DEFAULT ''", "mobile": "TEXT DEFAULT ''", "payment_condition": "TEXT DEFAULT ''",
                "supplier_return_days": "INTEGER DEFAULT 0", "customer_return_days": "INTEGER DEFAULT 0",
                "discount": "REAL DEFAULT 0"
            },
            "publications": {"supplier_code": "TEXT DEFAULT ''", "supplier_publication_code": "TEXT DEFAULT ''", "top25": "INTEGER DEFAULT 0"},
            "editions": {"legacy_code": "TEXT DEFAULT ''", "supplier_deadline": "TEXT DEFAULT ''", "customer_discount": "REAL DEFAULT 0", "supplier_id": "INTEGER"},
            "routes": {"employee_id": "INTEGER", "notes": "TEXT DEFAULT ''"},
            "documents": {"return_category": "TEXT DEFAULT ''"},
            "document_items": {"cancelled_quantity": "INTEGER DEFAULT 0"}
        }
        for table, additions in migrations.items():
            present = {row[1] for row in db.execute(f"PRAGMA table_info({table})")}
            for column, definition in additions.items():
                if column not in present:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        db.execute("CREATE INDEX IF NOT EXISTS idx_publications_barcode ON publications(barcode)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_editions_barcode ON editions(barcode)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_documents_kind_folio ON documents(kind,folio)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_item_cancellations_document ON item_cancellations(document_id,item_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_stock_lots_edition ON stock_lots(edition_id,supplier_id)")
        db.execute("CREATE INDEX IF NOT EXISTS idx_stock_lot_usage_item ON stock_lot_usage(item_id,lot_id)")
        already_loaded = db.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
        if not already_loaded and JSON_SOURCE.exists():
            source = json.loads(JSON_SOURCE.read_text(encoding="utf-8"))
            db.executemany(
                """INSERT OR IGNORE INTO customers
                (id,code,name,rfc,phone,email,address,city,credit_limit,balance,discount,active)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                [
                    (x.get("id"), x.get("code"), x.get("name") or "SIN NOMBRE", x.get("rfc", ""),
                     x.get("phone", ""), x.get("email", ""), x.get("address", ""), x.get("city", ""),
                     x.get("creditLimit", 0), x.get("balance", 0), x.get("discountPercent", 0), int(x.get("active", True)))
                    for x in source.get("customers", [])
                ],
            )
            db.executemany(
                """INSERT OR IGNORE INTO suppliers
                (id,code,name,rfc,phone,email,address,balance,active) VALUES (?,?,?,?,?,?,?,?,?)""",
                [(x.get("id"), x.get("code"), x.get("name") or "SIN NOMBRE", x.get("rfc", ""),
                  x.get("phone", ""), x.get("email", ""), x.get("address", ""),
                  x.get("balance", 0), int(x.get("active", True))) for x in source.get("suppliers", [])],
            )
            db.executemany(
                """INSERT OR IGNORE INTO publications
                (id,code,title,supplier_id,barcode,tax,monitored,active) VALUES (?,?,?,?,?,?,?,?)""",
                [(x.get("id"), x.get("code"), x.get("title") or "SIN TITULO", x.get("supplierId"),
                  x.get("barcode", ""), x.get("taxPercent", 0), int(x.get("monitored", False)),
                  int(x.get("active", True))) for x in source.get("publications", [])],
            )
            db.executemany(
                """INSERT OR IGNORE INTO editions
                (id,publication_id,number,name,barcode,arrival_date,return_deadline,price,stock,reserved,active)
                VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                [(x.get("id"), x.get("publicationId"), x.get("number", ""), x.get("name", ""),
                  x.get("barcode", ""), x.get("arrivalDate", "")[:10], x.get("returnDeadline", "")[:10],
                  x.get("price", 0), x.get("stock", 0), x.get("reserved", 0), int(x.get("active", True)))
                 for x in source.get("editions", [])],
            )


@app.get("/")
def index():
    initialize_database()
    with connection() as db:
        settings = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings")}
    return render_template("index.html", today=date.today().strftime("%d/%m/%Y"), settings=settings)


@app.get("/api/settings")
def get_settings():
    with connection() as db:
        return jsonify({row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings")})


@app.get("/api/estado")
def service_status():
    """Comprueba que la aplicación y su base de datos estén disponibles."""
    initialize_database()
    try:
        with connection() as db:
            db.execute("SELECT 1").fetchone()
        return jsonify({
            "estado": "disponible",
            "base_de_datos": "lista",
            "historial_original": find_legacy_database() is not None,
        })
    except sqlite3.Error:
        return jsonify({"estado": "no disponible", "base_de_datos": "sin acceso"}), 503


@app.get("/robots.txt")
def robots():
    """Evita que los buscadores anuncien accidentalmente la demostración."""
    return "User-agent: *\nDisallow: /\n", 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.post("/api/settings")
def save_settings():
    body = request.get_json(force=True)
    allowed = {"company_name", "system_name", "currency", "accent_color"}
    with connection() as db:
        for key, value in body.items():
            if key in allowed and str(value).strip():
                db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES(?,?)", (key, str(value).strip()))
    return jsonify({"ok": True})


@app.get("/api/company-image")
def company_image():
    if not COMPANY_IMAGE_PATH.exists():
        return "", 404
    with connection() as db:
        mime = db.execute("SELECT value FROM settings WHERE key='company_image'").fetchone()
    return send_file(COMPANY_IMAGE_PATH, mimetype=mime["value"] if mime else "image/png", max_age=0)


@app.post("/api/company-image")
def save_company_image():
    uploaded = request.files.get("image")
    if not uploaded:
        return jsonify({"error": "Selecciona una fotografía"}), 400
    content = uploaded.read(5 * 1024 * 1024 + 1)
    if len(content) > 5 * 1024 * 1024:
        return jsonify({"error": "La imagen no puede pesar más de 5 MB"}), 400
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif content.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        mime = "image/webp"
    else:
        return jsonify({"error": "Utiliza una imagen PNG, JPG o WEBP"}), 400
    DATA_DIR.mkdir(exist_ok=True)
    COMPANY_IMAGE_PATH.write_bytes(content)
    with connection() as db:
        db.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('company_image',?)", (mime,))
    return jsonify({"ok": True})


@app.get("/api/dashboard")
def dashboard():
    with connection() as db:
        values = dict(db.execute("""SELECT
            (SELECT COUNT(*) FROM customers WHERE active=1) active_customers,
            (SELECT COUNT(*) FROM publications WHERE active=1) publications,
            (SELECT COALESCE(SUM(stock),0) FROM editions) warehouse_stock,
            (SELECT COALESCE(SUM(stock_returns),0) FROM editions) return_stock""").fetchone())
        values["receivable_balance"] = db.execute("SELECT COALESCE(SUM(balance),0) FROM customers WHERE active=1").fetchone()[0]
        values["payable_balance"] = db.execute("SELECT COALESCE(SUM(balance),0) FROM suppliers WHERE active=1").fetchone()[0]
    return jsonify(values)


def excel_bytes(headers, rows, title):
    book = Workbook(write_only=True)
    sheet = book.create_sheet(title=title[:31])
    sheet.append(headers)
    for row in rows:
        sheet.append(["" if value is None else value for value in row])
    output = io.BytesIO()
    book.save(output)
    return output.getvalue()


@app.get("/api/respaldo/completo")
def full_backup():
    files = []
    with connection() as db:
        files.extend([
            ("Clientes.xlsx", ["Clave", "Nombre", "RFC", "Teléfono", "Correo", "Dirección", "Ciudad", "Estado", "Saldo", "Activo"],
             db.execute("SELECT code,name,rfc,phone,email,address,city,state,balance,CASE active WHEN 1 THEN 'Sí' ELSE 'No' END FROM customers ORDER BY name").fetchall()),
            ("Proveedores.xlsx", ["Clave", "Nombre", "RFC", "Teléfono", "Correo", "Dirección", "Ciudad", "Estado", "Descuento", "Saldo", "Activo"],
             db.execute("SELECT code,name,rfc,phone,email,address,city,state,discount,balance,CASE active WHEN 1 THEN 'Sí' ELSE 'No' END FROM suppliers ORDER BY name").fetchall()),
            ("Publicaciones.xlsx", ["Clave", "Título", "Clave del proveedor", "Código de barras", "IVA", "Activo"],
             db.execute("""SELECT p.code,p.title,s.code,p.barcode,p.tax,CASE p.active WHEN 1 THEN 'Sí' ELSE 'No' END
                         FROM publications p LEFT JOIN suppliers s ON s.id=p.supplier_id ORDER BY p.title""").fetchall()),
            ("Ediciones.xlsx", ["Clave de revista", "Clave de edición", "Número", "Nombre", "Clave del proveedor", "Código de barras", "Precio", "Descuento al cliente", "Bodega", "Devoluciones", "Fecha de entrada", "Fecha límite", "Activo"],
             db.execute("""SELECT p.code,e.legacy_code,e.number,e.name,s.code,e.barcode,e.price,e.customer_discount,e.stock,e.stock_returns,e.arrival_date,e.return_deadline,
                         CASE e.active WHEN 1 THEN 'Sí' ELSE 'No' END FROM editions e JOIN publications p ON p.id=e.publication_id
                         LEFT JOIN suppliers s ON s.id=COALESCE(e.supplier_id,p.supplier_id)
                         ORDER BY p.title,e.number""").fetchall()),
            ("Lotes de inventario.xlsx", ["Lote", "Producto", "Revista", "Edición", "Proveedor", "Recibidos", "Disponibles", "Fecha", "Folio de compra"],
             db.execute("""SELECT l.lot_code,p.code,p.title,e.number,s.name,l.received_quantity,l.available_quantity,
                         l.received_date,d.folio FROM stock_lots l JOIN editions e ON e.id=l.edition_id
                         JOIN publications p ON p.id=e.publication_id LEFT JOIN suppliers s ON s.id=l.supplier_id
                         LEFT JOIN documents d ON d.id=l.document_id ORDER BY l.received_date,l.id""").fetchall()),
            ("Paquetes.xlsx", ["Clave del cliente", "Cliente", "Clave de revista", "Publicación", "Cantidad", "Fecha de reparto"],
             db.execute("""SELECT c.code,c.name,p.code,p.title,k.quantity,k.distribution_date FROM packages k
                         JOIN customers c ON c.id=k.customer_id JOIN publications p ON p.id=k.publication_id
                         WHERE k.active=1 ORDER BY c.name,p.title""").fetchall()),
            ("Pedidos.xlsx", ["Folio", "Fecha", "Clave del cliente", "Cliente", "Estado", "Cantidad de revistas"],
             db.execute("""SELECT o.id,o.order_date,c.code,c.name,o.status,COALESCE(SUM(i.quantity),0) FROM orders o
                         JOIN customers c ON c.id=o.customer_id LEFT JOIN order_items i ON i.order_id=o.id
                         GROUP BY o.id ORDER BY o.order_date,o.id""").fetchall()),
            ("Operaciones actuales.xlsx", ["Folio", "Tipo", "Fecha", "Clave", "Cliente o proveedor", "Categoría", "Notas", "Subtotal", "Descuento", "IVA", "Total", "Estado"],
             db.execute("""SELECT d.folio,d.kind,d.document_date,d.party_code,d.party_name,d.return_category,d.notes,
                         d.subtotal,d.discount,d.tax,d.total,
                         CASE WHEN d.status=2 THEN 'Cancelada'
                              WHEN EXISTS(SELECT 1 FROM item_cancellations c WHERE c.document_id=d.id) THEN 'Parcial'
                              ELSE 'Activa' END
                         FROM documents d ORDER BY d.document_date,d.id""").fetchall()),
            ("Partidas actuales.xlsx", ["Folio", "Producto", "Revista", "Edición", "Cantidad vendida", "Cantidad cancelada", "Cantidad actual", "Precio", "Descuento", "IVA", "Importe original", "Importe actual"],
             db.execute("""SELECT d.folio,i.publication_code,i.title,i.edition_number,i.quantity,
                         COALESCE(i.cancelled_quantity,0),i.quantity-COALESCE(i.cancelled_quantity,0),
                         i.price,i.discount,i.tax,i.amount,
                         CASE WHEN i.quantity>0 THEN ROUND(i.amount*(i.quantity-COALESCE(i.cancelled_quantity,0))/i.quantity,2) ELSE 0 END
                         FROM document_items i JOIN documents d ON d.id=i.document_id ORDER BY d.id,i.id""").fetchall()),
            ("Cancelaciones de productos.xlsx", ["Folio", "Fecha de venta", "Cliente", "Producto", "Revista", "Edición", "Cantidad cancelada", "Subtotal", "Descuento", "IVA", "Importe", "Motivo", "Fecha de cancelación"],
             db.execute("""SELECT d.folio,d.document_date,d.party_name,i.publication_code,i.title,i.edition_number,
                         c.quantity,c.subtotal,c.discount,c.tax,c.total,c.reason,c.canceled_at
                         FROM item_cancellations c JOIN documents d ON d.id=c.document_id
                         JOIN document_items i ON i.id=c.item_id ORDER BY c.canceled_at,c.id""").fetchall()),
            ("Rutas de reparto.xlsx", ["Ruta", "Repartidor", "Clave del cliente", "Tienda", "Orden", "Categoría", "Dirección", "Ciudad"],
             db.execute("""SELECT r.name,e.name,c.code,c.name,c.distribution_order,g.name,c.address,c.city
                         FROM routes r LEFT JOIN employees e ON e.id=r.employee_id LEFT JOIN customers c ON c.route_id=r.id
                         LEFT JOIN customer_groups g ON g.id=c.group_id ORDER BY r.name,c.distribution_order,c.name""").fetchall()),
        ])
    if find_legacy_database() is not None:
        with legacy_connection() as old:
            legacy_exports = [
                ("Compras.xlsx", ["Folio", "Factura", "Fecha", "Clave del proveedor", "Proveedor", "Revista", "Edición", "Cantidad", "Precio", "Importe", "Estado"],
                 """SELECT F.FOLIINTEFACTCOMP,F.FOLIFACTCOMP,F.FECHENTRFACTCOMP,F.CLAVPROVFACTCOMP,P.NOMBPROV,D.CLAVREVIDETAFACTCOMP,D.CLAVEDICDETAFACTCOMP,D.CANTREVIDETAFACTCOMP,D.PRECREVIDETAFACTCOMP,D.IMPODETAFACTCOMP,CASE F.STATFACTCOMP WHEN 2 THEN 'Cancelada' ELSE 'Activa' END FROM FACTCOMP F JOIN PROVEEDORES P ON P.CLAVPROV=F.CLAVPROVFACTCOMP JOIN DETAFACTCOMP D ON D.FOLIDETAFACTCOMP=F.FOLIINTEFACTCOMP ORDER BY F.FOLIINTEFACTCOMP"""),
                ("Ventas.xlsx", ["Folio", "Fecha", "Clave del cliente", "Cliente", "Tipo", "Revista", "Edición", "Cantidad", "Precio", "Importe", "Total", "Estado"],
                 """SELECT F.FOLIFACTVENT,F.FECHFACTVENT,F.CLAVCLIEFACTVENT,C.NOMBCLIE,F.TIPOVENTFACTVENT,D.CLAVREVIDETAFACTVENT,D.CLAVEDICDETAFACTVENT,D.CANTREVIDETAFACTVENT,D.PRECREVIDETAFACTVENT,D.IMPOREVIDETAFACTVENT,F.TOTAFACTVENT,CASE F.STATFACTVENT WHEN 2 THEN 'Cancelada' ELSE 'Activa' END FROM FACTVENT F JOIN CLIENTES C ON C.CLAVCLIE=F.CLAVCLIEFACTVENT JOIN DETAFACTVENT D ON D.FOLIDETAFACTVENT=F.FOLIFACTVENT ORDER BY F.FOLIFACTVENT"""),
                ("Devoluciones de clientes.xlsx", ["Folio", "Fecha", "Clave del cliente", "Cliente", "Tipo", "Revista", "Edición", "Cantidad", "Importe", "Total", "Estado"],
                 """SELECT F.FOLIDEVOCLIE,F.FECHDEVOCLIE,F.CLAVCLIEDEVOCLIE,C.NOMBCLIE,F.TIPODEVOCLIE,D.CLAVREVIDETADEVOCLIE,D.CLAVEDICDETADEVOCLIE,D.CANTREVIDETADEVOCLIE,D.IMPOREVIDETADEVOCLIE,F.TOTADEVOCLIE,CASE F.STATDEVOCLIE WHEN 2 THEN 'Cancelada' ELSE 'Activa' END FROM DEVOCLIE F JOIN CLIENTES C ON C.CLAVCLIE=F.CLAVCLIEDEVOCLIE JOIN DETADEVOCLIE D ON D.FOLIDETADEVOCLIE=F.FOLIDEVOCLIE ORDER BY F.FOLIDEVOCLIE"""),
                ("Devoluciones a proveedores.xlsx", ["Folio", "Referencia", "Fecha", "Clave del proveedor", "Proveedor", "Revista", "Edición", "Cantidad", "Importe", "Total", "Estado"],
                 """SELECT F.FOLIDEVOPROV,F.FOLICOMPDEVOPROV,F.FECHDEVOPROV,F.CLAVPROVDEVOPROV,P.NOMBPROV,D.CLAVREVIDETADEVOPROV,D.CLAVEDICDETADEVOPROV,D.CANTREVIDETADEVOPROV,D.IMPODETADEVOPROV,F.TOTADEVOPROV,F.STATDEVOPROV FROM DEVOPROV F JOIN PROVEEDORES P ON P.CLAVPROV=F.CLAVPROVDEVOPROV JOIN DETADEVOPROV D ON D.FOLIDETADEVOPROV=F.FOLIDEVOPROV ORDER BY F.FOLIDEVOPROV"""),
                ("Cuentas por cobrar.xlsx", ["Movimiento", "Fecha", "Clave del cliente", "Cliente", "Concepto", "Documento", "Cargo", "Abono", "Referencia"],
                 """SELECT X.NOCUENCOBR,X.FECHENTRCUENCOBR,X.CLAVCLIECUENCOBR,C.NOMBCLIE,T.NOMBCUEN,X.DOCUCUENCOBR,X.CARGCUENCOBR,X.ABONCUENCOBR,X.REFECUENCOBR FROM CUENXCOBR X JOIN CLIENTES C ON C.CLAVCLIE=X.CLAVCLIECUENCOBR JOIN CUENTAS T ON T.CLAVCUEN=X.CLAVCUENCUENCOBR WHERE X.STATCUENCOBR<>2 ORDER BY X.NOCUENCOBR"""),
                ("Cuentas por pagar.xlsx", ["Movimiento", "Fecha", "Clave del proveedor", "Proveedor", "Concepto", "Documento", "Importe", "Saldo"],
                 """SELECT X.FOLICUENPORPAGA,X.FECHENTRCUENPORPAGA,X.CLAVPROVCUENPORPAGA,P.NOMBPROV,T.NOMBCUEN,X.NUMEDOCUCUENPORPAGA,X.CANTCUENPORPAGA,X.SALDCUENPORPAGA FROM CUENPORPAGA X JOIN PROVEEDORES P ON P.CLAVPROV=X.CLAVPROVCUENPORPAGA JOIN CUENTAS T ON T.CLAVCUEN=X.CLAVCUENCUENPORPAGA WHERE X.STATCUENPORPAGA<>2 ORDER BY X.FOLICUENPORPAGA"""),
                ("Caja.xlsx", ["Movimiento", "Fecha", "Clave del cliente", "Cliente", "Cobrado", "Efectivo", "Cambio", "Retiro", "Observaciones"],
                 """SELECT R.NOPARTCAJAREGI,R.FECHCAJAREGI,R.CLAVCLIECAJAREGI,C.NOMBCLIE,R.TOTACOBRCAJAREGI,R.EFECCAJAREGI,R.CAMBCAJAREGI,R.RETICAJAREGI,R.OBSEVALECAJAREGI FROM CAJAREGI R JOIN CLIENTES C ON C.CLAVCLIE=R.CLAVCLIECAJAREGI WHERE R.STATCAJAREGI<>2 ORDER BY R.NOPARTCAJAREGI"""),
                ("Traspasos.xlsx", ["Folio", "Fecha", "Origen", "Destino", "Concepto", "Revista", "Edición", "Cantidad", "Observaciones", "Estado"],
                 """SELECT A.FOLIAJUS,A.FECHAJUS,A.ORIGAJUS,A.DESTAJUS,T.CONCTIPO,D.CLAVREVIDETAAJUS,D.CLAVEDICDETAAJUS,D.CANTDETAAJUS,A.OBSERVACION,A.STATAJUS FROM AJUSTES A JOIN TIPOMOVI T ON T.CLAVTIPO=A.TIPOMOVIAJUS LEFT JOIN DETAAJUS D ON D.FOLIAJUSDETAAJUS=A.FOLIAJUS ORDER BY A.FOLIAJUS"""),
            ]
            for filename, headers, sql in legacy_exports:
                files.append((filename, headers, old.execute(sql)))
            archive = io.BytesIO()
            with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
                zipped.writestr("LEEME.txt", "Este respaldo contiene un archivo de Excel por cada módulo. Guárdelo en un lugar seguro.\n")
                for filename, headers, rows in files:
                    zipped.writestr(filename, excel_bytes(headers, rows, Path(filename).stem))
    else:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zipped:
            for filename, headers, rows in files:
                zipped.writestr(filename, excel_bytes(headers, rows, Path(filename).stem))
    archive.seek(0)
    return send_file(archive, mimetype="application/zip", as_attachment=True,
                     download_name=f"Respaldo-{date.today().isoformat()}.zip")


def migration_layout():
    book = Workbook()
    info = book.active
    info.title = "INSTRUCCIONES"
    instructions = [
        ["FORMATO PARA MIGRAR INFORMACIÓN"],
        ["Llene únicamente las hojas que necesite. No cambie los nombres de las hojas ni de las columnas."],
        ["Las claves relacionan clientes, proveedores, publicaciones y ediciones."],
        ["En la columna Activo escriba Sí o No. Las fechas deben escribirse como año-mes-día."],
        ["Al importar, los registros con una clave existente se actualizarán; los demás se agregarán."],
    ]
    for row in instructions: info.append(row)
    layouts = {
        "Clientes": ["Clave", "Nombre", "RFC", "Teléfono", "Correo", "Dirección", "Ciudad", "Estado", "Saldo", "Activo"],
        "Proveedores": ["Clave", "Nombre", "RFC", "Teléfono", "Correo", "Dirección", "Ciudad", "Estado", "Descuento", "Saldo", "Activo"],
        "Publicaciones": ["Clave", "Título", "Clave del proveedor", "Código de barras", "IVA", "Activo"],
        "Ediciones": ["Clave de revista", "Clave de edición", "Número", "Nombre", "Clave del proveedor", "Código de barras", "Precio", "Descuento al cliente", "Bodega", "Devoluciones", "Fecha de entrada", "Fecha límite", "Activo"],
        "Paquetes": ["Clave del cliente", "Clave de revista", "Cantidad", "Fecha de reparto"],
    }
    for name, headers in layouts.items():
        sheet = book.create_sheet(name)
        sheet.append(headers)
        sheet.freeze_panes = "A2"
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="2563EB")
        for index, header in enumerate(headers, 1):
            sheet.column_dimensions[get_column_letter(index)].width = max(16, len(header) + 3)
    output = io.BytesIO(); book.save(output); output.seek(0)
    return output


@app.get("/api/respaldo/formato")
def download_migration_layout():
    return send_file(migration_layout(),
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                     as_attachment=True, download_name="Formato-para-migrar-informacion.xlsx")


def yes(value):
    return 1 if str(value or "Sí").strip().lower() in {"sí", "si", "s", "1", "verdadero"} else 0


@app.post("/api/respaldo/importar")
def import_migration_layout():
    uploaded = request.files.get("archivo")
    if not uploaded or not uploaded.filename.lower().endswith(".xlsx"):
        return jsonify({"error": "Seleccione un archivo de Excel con terminación .xlsx"}), 400
    try:
        book = load_workbook(uploaded.stream, read_only=True, data_only=True)
        required = {"Clientes", "Proveedores", "Publicaciones", "Ediciones", "Paquetes"}
        missing = required.difference(book.sheetnames)
        if missing:
            raise ValueError("Faltan las hojas: " + ", ".join(sorted(missing)))
        counts = {name: 0 for name in required}
        with connection() as db:
            def records(sheet_name):
                rows = book[sheet_name].iter_rows(values_only=True)
                headers = [str(value or "").strip() for value in next(rows)]
                for values in rows:
                    record = dict(zip(headers, values))
                    if any(value not in (None, "") for value in values): yield record
            for r in records("Clientes"):
                code = str(r.get("Clave") or "").strip(); name = str(r.get("Nombre") or "").strip()
                if not code or not name: raise ValueError("Cada cliente necesita Clave y Nombre")
                db.execute("""INSERT INTO customers(code,name,rfc,phone,email,address,city,state,balance,active)
                    VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name,rfc=excluded.rfc,
                    phone=excluded.phone,email=excluded.email,address=excluded.address,city=excluded.city,state=excluded.state,
                    balance=excluded.balance,active=excluded.active""", (code,name,r.get("RFC") or "",r.get("Teléfono") or "",
                    r.get("Correo") or "",r.get("Dirección") or "",r.get("Ciudad") or "",r.get("Estado") or "",
                    number(r.get("Saldo")),yes(r.get("Activo")))); counts["Clientes"]+=1
            for r in records("Proveedores"):
                code = str(r.get("Clave") or "").strip(); name = str(r.get("Nombre") or "").strip()
                if not code or not name: raise ValueError("Cada proveedor necesita Clave y Nombre")
                db.execute("""INSERT INTO suppliers(code,name,rfc,phone,email,address,city,state,discount,balance,active)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(code) DO UPDATE SET name=excluded.name,rfc=excluded.rfc,
                    phone=excluded.phone,email=excluded.email,address=excluded.address,city=excluded.city,state=excluded.state,
                    discount=excluded.discount,balance=excluded.balance,active=excluded.active""", (code,name,r.get("RFC") or "",r.get("Teléfono") or "",
                    r.get("Correo") or "",r.get("Dirección") or "",r.get("Ciudad") or "",r.get("Estado") or "",
                    number(r.get("Descuento")),number(r.get("Saldo")),yes(r.get("Activo")))); counts["Proveedores"]+=1
            for r in records("Publicaciones"):
                code=str(r.get("Clave") or "").strip(); title=str(r.get("Título") or "").strip(); supplier_code=str(r.get("Clave del proveedor") or "").strip()
                supplier=db.execute("SELECT id FROM suppliers WHERE code=?",(supplier_code,)).fetchone()
                if not code or not title: raise ValueError(f"Revise la publicación {code or '(sin clave)'}")
                if supplier_code and not supplier: raise ValueError(f"No existe el proveedor {supplier_code} de la publicación {code}")
                db.execute("""INSERT INTO publications(code,title,supplier_id,barcode,tax,active) VALUES(?,?,?,?,?,?)
                    ON CONFLICT(code) DO UPDATE SET title=excluded.title,supplier_id=excluded.supplier_id,
                    barcode=excluded.barcode,tax=excluded.tax,active=excluded.active""",(code,title,supplier["id"] if supplier else None,r.get("Código de barras") or "",number(r.get("IVA")),yes(r.get("Activo"))));counts["Publicaciones"]+=1
            for r in records("Ediciones"):
                publication_code=str(r.get("Clave de revista") or "").strip(); legacy_code=str(r.get("Clave de edición") or "").strip()
                publication=db.execute("SELECT id FROM publications WHERE code=?",(publication_code,)).fetchone()
                supplier_code=str(r.get("Clave del proveedor") or "").strip()
                supplier=db.execute("SELECT id FROM suppliers WHERE code=?",(supplier_code,)).fetchone() if supplier_code else None
                if not publication or not legacy_code: raise ValueError(f"Revise la edición {legacy_code or '(sin clave)'} y su revista")
                current=db.execute("SELECT id FROM editions WHERE publication_id=? AND legacy_code=?",(publication["id"],legacy_code)).fetchone()
                values=(str(r.get("Número") or ""),r.get("Nombre") or legacy_code,supplier["id"] if supplier else None,str(r.get("Código de barras") or ""),number(r.get("Precio")),number(r.get("Descuento al cliente")),number(r.get("Bodega")),number(r.get("Devoluciones")),str(r.get("Fecha de entrada") or ""),str(r.get("Fecha límite") or ""),yes(r.get("Activo")))
                if current: db.execute("UPDATE editions SET number=?,name=?,supplier_id=?,barcode=?,price=?,customer_discount=?,stock=?,stock_returns=?,arrival_date=?,return_deadline=?,active=? WHERE id=?",(*values,current["id"]))
                else: db.execute("""INSERT INTO editions(publication_id,legacy_code,number,name,supplier_id,barcode,price,customer_discount,stock,stock_returns,arrival_date,return_deadline,active)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",(publication["id"],legacy_code,*values));counts["Ediciones"]+=1
            for r in records("Paquetes"):
                customer=db.execute("SELECT id FROM customers WHERE code=?",(str(r.get("Clave del cliente") or "").strip(),)).fetchone()
                publication=db.execute("SELECT id FROM publications WHERE code=?",(str(r.get("Clave de revista") or "").strip(),)).fetchone()
                if not customer or not publication: raise ValueError("Un paquete contiene un cliente o publicación inexistente")
                current=db.execute("SELECT id FROM packages WHERE customer_id=? AND publication_id=?",(customer["id"],publication["id"])).fetchone()
                if current: db.execute("UPDATE packages SET quantity=?,distribution_date=?,active=1 WHERE id=?",(int(number(r.get("Cantidad"))),str(r.get("Fecha de reparto") or ""),current["id"]))
                else: db.execute("INSERT INTO packages(customer_id,publication_id,quantity,distribution_date,active) VALUES(?,?,?,?,1)",(customer["id"],publication["id"],int(number(r.get("Cantidad"))),str(r.get("Fecha de reparto") or "")));counts["Paquetes"]+=1
        return jsonify({"ok": True, "mensaje": "La información se integró correctamente", "registros": counts})
    except (ValueError, KeyError, sqlite3.Error, zipfile.BadZipFile) as exc:
        return jsonify({"error": f"No se pudo leer el archivo: {exc}"}), 400


@app.get("/api/<entity>")
def list_entity(entity: str):
    config = {
        "customers": ("customers c LEFT JOIN customer_groups g ON g.id=c.group_id LEFT JOIN routes r ON r.id=c.route_id", "c.id, c.code, c.name, c.rfc, c.phone, c.city, c.balance, c.active, c.group_id, g.name category, c.route_id, r.name route", "c.name"),
        "suppliers": ("suppliers", "id, code, name, rfc, phone, discount, balance, active", "name"),
        "publications": ("publications p LEFT JOIN suppliers s ON s.id=p.supplier_id", "p.id, p.code, p.title, p.barcode, p.tax, p.active, p.supplier_id, s.name supplier", "p.title"),
        "editions": ("editions e JOIN publications p ON p.id=e.publication_id LEFT JOIN suppliers s ON s.id=COALESCE(e.supplier_id,p.supplier_id)",
                     "e.id, p.code publication_code, p.title, p.tax, e.number, e.name, e.barcode, e.price, e.customer_discount, e.stock, e.stock_returns, e.reserved, e.arrival_date, COALESCE(e.supplier_id,p.supplier_id) supplier_id, s.name supplier", "p.title"),
        "operations": ("documents", "id, kind, folio, document_date operation_date, party_code, party_name, total", "id DESC"),
        "priorities": ("priorities", "code, percentage", "code"),
        "groups": ("customer_groups", "id, name, accumulated, active", "name"),
        "routes": ("routes r LEFT JOIN employees e ON e.id=r.employee_id LEFT JOIN customers c ON c.route_id=r.id AND c.active=1", "r.id, r.name, r.employee_id, e.name employee, r.notes, r.active, COUNT(c.id) customers", "r.name"),
        "employees": ("employees", "id, name, position, area, active", "name"),
        "account_types": ("account_types", "id, name, kind, active", "id"),
        "movement_types": ("movement_types", "id, concept, kind, active", "id"),
        "packages": ("packages k JOIN customers c ON c.id=k.customer_id JOIN publications p ON p.id=k.publication_id LEFT JOIN suppliers s ON s.id=p.supplier_id",
                     "k.id, c.code customer_code, c.name customer, p.code publication_code, p.title, s.name supplier, k.quantity, k.distribution_date", "c.name,p.title"),
    }
    if entity not in config:
        return jsonify({"error": "Catálogo desconocido"}), 404
    table, fields, ordering = config[entity]
    term = request.args.get("q", "").strip()
    limit = min(int(request.args.get("limit", 250)), 1000)
    where, params = "", []
    if term:
        searchable = {"customers": "c.name", "suppliers": "name", "publications": "p.title",
                      "editions": "p.title", "operations": "party_name", "priorities": "code",
                      "groups": "name", "routes": "name", "employees": "name", "account_types": "name",
                      "movement_types": "concept", "packages": "c.name"}[entity]
        if entity == "customers":
            where, params = " WHERE (c.name LIKE ? OR c.code LIKE ? OR c.rfc LIKE ? OR c.phone LIKE ? OR c.city LIKE ? OR g.name LIKE ? OR r.name LIKE ?)", [f"%{term}%"] * 7
        elif entity == "suppliers":
            where, params = " WHERE (name LIKE ? OR code LIKE ? OR rfc LIKE ? OR phone LIKE ?)", [f"%{term}%"] * 4
        elif entity == "publications":
            where, params = " WHERE (p.title LIKE ? OR p.code LIKE ? OR p.barcode LIKE ? OR s.name LIKE ?)", [f"%{term}%"] * 4
        elif entity == "editions":
            where, params = " WHERE (p.title LIKE ? OR p.code LIKE ? OR e.number LIKE ? OR e.name LIKE ? OR e.barcode LIKE ? OR s.name LIKE ?)", [f"%{term}%"] * 6
        elif entity == "routes":
            where, params = " WHERE (r.name LIKE ? OR e.name LIKE ? OR r.notes LIKE ?)", [f"%{term}%"] * 3
        elif entity == "packages":
            where, params = " WHERE (c.name LIKE ? OR c.code LIKE ? OR p.title LIKE ? OR p.code LIKE ? OR s.name LIKE ?)", [f"%{term}%"] * 5
        else:
            where, params = f" WHERE {searchable} LIKE ?", [f"%{term}%"]
    supplier = request.args.get("supplier", "").strip()
    if supplier and entity in {"publications", "editions", "packages"}:
        expression = "COALESCE(e.supplier_id,p.supplier_id)" if entity == "editions" else "p.supplier_id"
        where += (" AND " if where else " WHERE ") + f"CAST({expression} AS TEXT)=?"
        params.append(supplier)
    category = request.args.get("category", "").strip()
    if category and entity == "customers":
        where += (" AND " if where else " WHERE ") + "CAST(c.group_id AS TEXT)=?"
        params.append(category)
    quantity_state = request.args.get("quantity_state", "").strip()
    if entity == "packages" and quantity_state in {"with", "without"}:
        operator = ">" if quantity_state == "with" else "="
        where += (" AND " if where else " WHERE ") + f"k.quantity {operator} 0"
    group = " GROUP BY r.id" if entity == "routes" else ""
    with connection() as db:
        rows = db.execute(f"SELECT {fields} FROM {table}{where}{group} ORDER BY {ordering} LIMIT ?", (*params, limit)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.post("/api/<entity>")
def save_entity(entity: str):
    body = request.get_json(force=True)
    specs = {
        "customers": ("customers", ["code", "name", "rfc", "phone", "email", "address", "city", "credit_limit", "balance", "discount", "priority", "group_id", "legal_name", "postal_code", "state", "fax", "classification", "zone", "payment_condition", "payment_term", "first_payment_day", "second_payment_day", "buyer", "payer", "representative", "return_percentage", "route_id", "distribution_order"], "name"),
        "suppliers": ("suppliers", ["code", "name", "rfc", "phone", "email", "address", "discount", "balance", "legal_name", "city", "state", "postal_code", "mobile", "payment_condition", "supplier_return_days", "customer_return_days"], "name"),
        "publications": ("publications", ["code", "title", "supplier_id", "barcode", "tax", "supplier_publication_code", "top25"], "title"),
        "operations": ("operations", ["kind", "folio", "operation_date", "party_code", "party_name", "total", "notes"], "folio"),
        "priorities": ("priorities", ["code", "percentage"], "code"),
        "groups": ("customer_groups", ["name", "accumulated", "active"], "name"),
        "routes": ("routes", ["name", "employee_id", "notes", "active"], "name"),
        "employees": ("employees", ["name", "position", "area", "active"], "name"),
        "account_types": ("account_types", ["name", "kind", "active"], "name"),
        "movement_types": ("movement_types", ["concept", "kind", "active"], "concept"),
    }
    if entity not in specs:
        return jsonify({"error": "Operación no disponible"}), 404
    table, fields, required = specs[entity]
    if not str(body.get(required, "")).strip():
        return jsonify({"error": f"El campo {required} es obligatorio"}), 400
    values = [clean_reference(body.get(field, 1 if field == "active" else "")) if field in {"supplier_id", "group_id", "route_id", "employee_id"} else body.get(field, 1 if field == "active" else "") for field in fields]
    placeholders = ",".join("?" for _ in fields)
    try:
        with connection() as db:
            if entity == "suppliers" and not str(body.get("code", "")).strip():
                numeric_codes = [int(row[0]) for row in db.execute("SELECT code FROM suppliers WHERE code GLOB '[0-9]*'") if str(row[0]).isdigit()]
                body["code"] = str(max(numeric_codes, default=0) + 1)
                values[fields.index("code")] = body["code"]
            cursor = db.execute(f"INSERT INTO {table} ({','.join(fields)}) VALUES ({placeholders})", values)
            new_id = cursor.lastrowid
        return jsonify({"ok": True, "id": new_id})
    except sqlite3.IntegrityError as exc:
        return jsonify({"error": str(exc)}), 409


CRUD_SPECS = {
    "customers": ("customers", "id", ["code", "name", "rfc", "phone", "email", "address", "city", "credit_limit", "balance", "discount", "priority", "group_id", "legal_name", "postal_code", "state", "fax", "classification", "zone", "payment_condition", "payment_term", "first_payment_day", "second_payment_day", "buyer", "payer", "representative", "return_percentage", "route_id", "distribution_order", "active"]),
    "suppliers": ("suppliers", "id", ["code", "name", "rfc", "phone", "email", "address", "discount", "balance", "legal_name", "city", "state", "postal_code", "mobile", "payment_condition", "supplier_return_days", "customer_return_days", "active"]),
    "publications": ("publications", "id", ["code", "title", "supplier_id", "barcode", "tax", "supplier_publication_code", "top25", "active"]),
    "editions": ("editions", "id", ["number", "name", "barcode", "arrival_date", "return_deadline", "price", "stock", "stock_returns", "active", "legacy_code", "supplier_deadline", "customer_discount", "supplier_id"]),
    "priorities": ("priorities", "code", ["code", "percentage"]),
    "groups": ("customer_groups", "id", ["name", "accumulated", "active"]),
    "routes": ("routes", "id", ["name", "employee_id", "notes", "active"]),
    "employees": ("employees", "id", ["name", "position", "area", "active"]),
    "account_types": ("account_types", "id", ["name", "kind", "active"]),
    "movement_types": ("movement_types", "id", ["concept", "kind", "active"]),
    "packages": ("packages", "id", ["quantity", "distribution_date", "active"]),
}


def clean_reference(value):
    return None if value in (None, "", "0") else value


@app.get("/api/<entity>/<key>")
def get_entity(entity: str, key: str):
    if entity not in CRUD_SPECS:
        return jsonify({"error": "Catálogo desconocido"}), 404
    table, primary_key, _ = CRUD_SPECS[entity]
    with connection() as db:
        row = db.execute(f"SELECT * FROM {table} WHERE {primary_key}=?", (key,)).fetchone()
        if not row:
            return jsonify({"error": "El registro no existe"}), 404
        result = dict(row)
        if entity == "editions":
            publication = db.execute("SELECT code FROM publications WHERE id=?", (row["publication_id"],)).fetchone()
            result["publication_code"] = publication["code"] if publication else ""
        elif entity == "packages":
            customer = db.execute("SELECT code FROM customers WHERE id=?", (row["customer_id"],)).fetchone()
            publication = db.execute("SELECT code FROM publications WHERE id=?", (row["publication_id"],)).fetchone()
            result.update(customer_code=customer["code"] if customer else "", publication_code=publication["code"] if publication else "")
    return jsonify(result)


@app.put("/api/<entity>/<key>")
def update_entity(entity: str, key: str):
    if entity not in CRUD_SPECS:
        return jsonify({"error": "Catálogo desconocido"}), 404
    body = request.get_json(force=True)
    table, primary_key, fields = CRUD_SPECS[entity]
    try:
        with connection() as db:
            if not db.execute(f"SELECT 1 FROM {table} WHERE {primary_key}=?", (key,)).fetchone():
                return jsonify({"error": "El registro no existe"}), 404
            if entity == "editions":
                publication = db.execute("SELECT id FROM publications WHERE code=?", (str(body.get("publication_code", "")).strip(),)).fetchone()
                if not publication:
                    raise ValueError("La publicación no existe")
                db.execute("UPDATE editions SET publication_id=? WHERE id=?", (publication["id"], key))
            elif entity == "packages":
                customer = db.execute("SELECT id FROM customers WHERE code=?", (str(body.get("customer_code", "")).strip(),)).fetchone()
                publication = db.execute("SELECT id FROM publications WHERE code=?", (str(body.get("publication_code", "")).strip(),)).fetchone()
                if not customer or not publication:
                    raise ValueError("El cliente o la publicación no existe")
                db.execute("UPDATE packages SET customer_id=?,publication_id=? WHERE id=?", (customer["id"], publication["id"], key))
            assignments, values = [], []
            for field in fields:
                if field in body and not (field == primary_key and entity == "priorities"):
                    value = body[field]
                    if field in {"supplier_id", "group_id", "route_id", "employee_id"}:
                        value = clean_reference(value)
                    assignments.append(f"{field}=?"); values.append(value)
            if not assignments:
                raise ValueError("No hay cambios para guardar")
            db.execute(f"UPDATE {table} SET {','.join(assignments)} WHERE {primary_key}=?", (*values, key))
        return jsonify({"ok": True})
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.delete("/api/<entity>/<key>")
def delete_entity(entity: str, key: str):
    if entity not in CRUD_SPECS:
        return jsonify({"error": "Catálogo desconocido"}), 404
    table, primary_key, fields = CRUD_SPECS[entity]
    with connection() as db:
        if "active" in fields:
            cursor = db.execute(f"UPDATE {table} SET active=0 WHERE {primary_key}=?", (key,))
        else:
            cursor = db.execute(f"DELETE FROM {table} WHERE {primary_key}=?", (key,))
    if not cursor.rowcount:
        return jsonify({"error": "El registro no existe"}), 404
    return jsonify({"ok": True})


@app.get("/api/options/<entity>")
def entity_options(entity: str):
    choices = {
        "employees": ("employees", "id", "name"), "groups": ("customer_groups", "id", "name"),
        "routes": ("routes", "id", "name"), "suppliers": ("suppliers", "id", "name"),
    }
    if entity not in choices:
        return jsonify({"error": "Lista desconocida"}), 404
    table, value, label = choices[entity]
    with connection() as db:
        rows = db.execute(f"SELECT {value} value,{label} label FROM {table} WHERE active=1 ORDER BY {label}").fetchall()
    return jsonify([dict(row) for row in rows])


@app.get("/api/routes/<int:route_id>/customers")
def route_customers(route_id: int):
    with connection() as db:
        if not db.execute("SELECT 1 FROM routes WHERE id=?", (route_id,)).fetchone():
            return jsonify({"error": "La ruta no existe"}), 404
        rows = db.execute("""SELECT id,code,name,address,city,classification,distribution_order,
            CASE WHEN route_id=? THEN 1 ELSE 0 END selected FROM customers WHERE active=1
            ORDER BY selected DESC,distribution_order,name""", (route_id,)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.put("/api/routes/<int:route_id>/customers")
def save_route_customers(route_id: int):
    selected = {int(value) for value in (request.get_json(force=True).get("customers") or [])}
    with connection() as db:
        if not db.execute("SELECT 1 FROM routes WHERE id=?", (route_id,)).fetchone():
            return jsonify({"error": "La ruta no existe"}), 404
        db.execute("UPDATE customers SET route_id=NULL WHERE route_id=?", (route_id,))
        if selected:
            placeholders = ",".join("?" for _ in selected)
            db.execute(f"UPDATE customers SET route_id=? WHERE id IN ({placeholders})", (route_id, *selected))
    return jsonify({"ok": True, "customers": len(selected)})


@app.post("/api/editions")
def save_edition():
    body = request.get_json(force=True)
    with connection() as db:
        publication = db.execute("SELECT id FROM publications WHERE code=?", (str(body.get("publication_code", "")),)).fetchone()
        if not publication:
            return jsonify({"error": "La revista no existe"}), 404
        cursor = db.execute(
            """INSERT INTO editions
            (publication_id,number,name,barcode,arrival_date,return_deadline,price,stock,stock_returns,reserved,
             active,legacy_code,supplier_deadline,customer_discount,supplier_id)
            VALUES(?,?,?,?,?,?,?,?,?,0,1,?,?,?,?)""",
            (publication["id"], str(body.get("number", "")), body.get("name", ""), body.get("barcode", ""),
             body.get("arrival_date", ""), body.get("return_deadline", ""), number(body.get("price")),
             number(body.get("stock")), number(body.get("stock_returns")), body.get("legacy_code", ""),
             body.get("supplier_deadline", ""), number(body.get("customer_discount")), clean_reference(body.get("supplier_id"))),
        )
    return jsonify({"ok": True, "id": cursor.lastrowid})


@app.post("/api/packages")
def save_package():
    body = request.get_json(force=True)
    customer_code = str(body.get("customer_code", "")).strip()
    publication_code = str(body.get("publication_code", "")).strip()
    quantity = int(number(body.get("quantity")))
    if quantity < 0:
        return jsonify({"error": "La cantidad no puede ser negativa"}), 400
    with connection() as db:
        customer = db.execute("SELECT id FROM customers WHERE code=?", (customer_code,)).fetchone()
        publication = db.execute("SELECT id FROM publications WHERE code=?", (publication_code,)).fetchone()
        if not customer or not publication:
            return jsonify({"error": "Cliente o revista inexistente"}), 404
        current = db.execute("SELECT id FROM packages WHERE customer_id=? AND publication_id=?", (customer["id"], publication["id"])).fetchone()
        if current:
            db.execute("UPDATE packages SET quantity=?,distribution_date=?,active=1 WHERE id=?",
                       (quantity, body.get("distribution_date", ""), current["id"]))
            package_id = current["id"]
        else:
            package_id = (db.execute("SELECT COALESCE(MAX(id),0)+1 FROM packages").fetchone()[0])
            db.execute("INSERT INTO packages VALUES(?,?,?,?,?,1)",
                       (package_id, customer["id"], publication["id"], quantity, body.get("distribution_date", "")))
    return jsonify({"ok": True, "id": package_id})


@app.post("/api/account-entry")
def account_entry():
    body = request.get_json(force=True)
    ledger = str(body.get("ledger", "receivable"))
    party_code = str(body.get("party_code", "")).strip()
    account_type = int(number(body.get("account_type")))
    amount = number(body.get("amount"))
    if amount <= 0:
        return jsonify({"error": "El importe debe ser mayor que cero"}), 400
    with connection() as db:
        account = db.execute("SELECT kind FROM account_types WHERE id=? AND active=1", (account_type,)).fetchone()
        if not account:
            return jsonify({"error": "El tipo de cuenta no existe"}), 404
        is_charge = str(account["kind"]).upper() == "CARGO"
        entry_date = body.get("entry_date", date.today().isoformat())
        if ledger == "receivable":
            party = db.execute("SELECT id FROM customers WHERE code=?", (party_code,)).fetchone()
            if not party:
                return jsonify({"error": "El cliente no existe"}), 404
            cursor = db.execute(
                """INSERT INTO accounts_receivable(customer_id,account_type,charge,payment,entry_date,reference,status)
                   VALUES(?,?,?,?,?,?,1)""",
                (party["id"], account_type, amount if is_charge else 0, 0 if is_charge else amount,
                 entry_date, body.get("reference", "")),
            )
            db.execute("UPDATE customers SET balance=balance+? WHERE id=?", (amount if is_charge else -amount, party["id"]))
        else:
            party = db.execute("SELECT id FROM suppliers WHERE code=?", (party_code,)).fetchone()
            if not party:
                return jsonify({"error": "El proveedor no existe"}), 404
            signed = amount if is_charge else -amount
            cursor = db.execute(
                """INSERT INTO accounts_payable(supplier_id,account_type,amount,balance,entry_date,reference,status)
                   VALUES(?,?,?,?,?,?,1)""",
                (party["id"], account_type, signed, signed, entry_date, body.get("reference", "")),
            )
            db.execute("UPDATE suppliers SET balance=balance+? WHERE id=?", (signed, party["id"]))
    return jsonify({"ok": True, "id": cursor.lastrowid})


@app.post("/api/cash")
def save_cash():
    body = request.get_json(force=True)
    with connection() as db:
        customer = db.execute("SELECT id FROM customers WHERE code=?", (str(body.get("customer_code", "")),)).fetchone()
        if not customer:
            return jsonify({"error": "El cliente no existe"}), 404
        cash = number(body.get("cash")); charged = number(body.get("charged")); change = max(cash - charged, 0)
        cash_id = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM cash_register").fetchone()[0]
        db.execute(
            """INSERT INTO cash_register
               (id,employee_id,customer_id,charged,cash,change_amount,withdrawal,status,entry_date,notes)
               VALUES(?,1,?,?,?,?,?,1,?,?)""",
            (cash_id, customer["id"], charged, cash, change, number(body.get("withdrawal")),
             body.get("entry_date", date.today().isoformat()), body.get("notes", "")),
        )
        if charged > 0:
            db.execute("INSERT INTO cash_details VALUES(NULL,?,?,?,2)", (cash_id, None, charged))
            db.execute("""INSERT INTO accounts_receivable
                (customer_id,account_type,charge,payment,entry_date,reference,status)
                VALUES(?,2,0,?,?,?,1)""", (customer["id"], charged, body.get("entry_date", date.today().isoformat()), f"CAJA {cash_id}"))
            db.execute("UPDATE customers SET balance=balance-? WHERE id=?", (charged, customer["id"]))
    return jsonify({"ok": True, "id": cash_id, "change": change})


@app.post("/api/cancellations")
def cancel_legacy_document():
    body = request.get_json(force=True)
    category = str(body.get("category", "")).upper()
    folio = str(body.get("folio", "")).strip()
    allowed = {"PURCHASE", "SALE", "CUSTOMER_RETURN", "SUPPLIER_RETURN"}
    if category not in allowed or not folio:
        return jsonify({"error": "Tipo de documento o folio inválido"}), 400
    if find_legacy_database() is None:
        return jsonify({"error": "No se encontró el historial migrado"}), 404
    try:
        with legacy_connection() as old, connection() as db:
            if db.execute("SELECT 1 FROM legacy_cancellations WHERE category=? AND folio=?", (category, folio)).fetchone():
                raise ValueError("El documento ya fue cancelado")
            if category == "PURCHASE":
                header = old.execute("SELECT * FROM FACTCOMP WHERE CAST(FOLIINTEFACTCOMP AS TEXT)=?", (folio,)).fetchone()
                if not header: raise ValueError("No existe la compra")
                if header["STATFACTCOMP"] == 2: raise ValueError("La compra ya estaba cancelada")
                pending = old.execute("SELECT COUNT(*) FROM PEDIDOS WHERE FOLICOMPPEDI=? AND STATPEDI<>2", (int(folio),)).fetchone()[0]
                if pending: raise ValueError("La compra tiene pedidos; cancela primero esos pedidos")
                lines = old.execute("""SELECT CLAVREVIDETAFACTCOMP revista,CLAVEDICDETAFACTCOMP edicion,
                    CANTREVIDETAFACTCOMP cantidad FROM DETAFACTCOMP WHERE FOLIDETAFACTCOMP=? AND STATDETAFACTCOMP<>2""", (int(folio),)).fetchall()
                movement, store, sign = "CANCELACION DE COMPRA", "BODEGA", -1
                party_table, party_id, balance = "suppliers", str(header["CLAVPROVFACTCOMP"]), -number(header["TOTAFACTCOMP"])
            elif category == "SALE":
                header = old.execute("SELECT * FROM FACTVENT WHERE CAST(FOLIFACTVENT AS TEXT)=?", (folio,)).fetchone()
                if not header: raise ValueError("No existe la venta")
                if header["STATFACTVENT"] == 2: raise ValueError("La venta ya estaba cancelada")
                lines = old.execute("""SELECT CLAVREVIDETAFACTVENT revista,CLAVEDICDETAFACTVENT edicion,
                    CANTREVIDETAFACTVENT cantidad FROM DETAFACTVENT WHERE FOLIDETAFACTVENT=? AND STATREVIDETAFACTVENT<>2""", (int(folio),)).fetchall()
                movement, store, sign = "CANCELACION DE VENTA", "BODEGA", 1
                party_table, party_id = "customers", str(header["CLAVCLIEFACTVENT"])
                balance = -number(header["TOTAFACTVENT"]) if str(header["TIPOVENTFACTVENT"]).strip().upper()=="CREDITO" else 0
            elif category == "CUSTOMER_RETURN":
                header = old.execute("SELECT * FROM DEVOCLIE WHERE CAST(FOLIDEVOCLIE AS TEXT)=?", (folio,)).fetchone()
                if not header: raise ValueError("No existe la devolución del cliente")
                if header["STATDEVOCLIE"] == 2: raise ValueError("La devolución ya estaba cancelada")
                lines = old.execute("""SELECT CLAVREVIDETADEVOCLIE revista,CLAVEDICDETADEVOCLIE edicion,
                    CANTREVIDETADEVOCLIE cantidad FROM DETADEVOCLIE WHERE FOLIDETADEVOCLIE=? AND STATREVIDETADEVOCLIE<>2""", (int(folio),)).fetchall()
                movement, sign = "CANCELACION DE DEVOLUCION CLIENTE", -1
                store = "BODEGA" if str(header["TIPODEVOCLIE"]).strip().upper()=="CANCELACION" else "DEVOLUCIONES"
                party_table, party_id, balance = "customers", str(header["CLAVCLIEDEVOCLIE"]), number(header["TOTADEVOCLIE"])
            else:
                header = old.execute("SELECT * FROM DEVOPROV WHERE CAST(FOLIDEVOPROV AS TEXT)=?", (folio,)).fetchone()
                if not header: raise ValueError("No existe la devolución al proveedor")
                if header["STATDEVOPROV"] == 2: raise ValueError("La devolución ya estaba cancelada")
                lines = old.execute("""SELECT CLAVREVIDETADEVOPROV revista,CLAVEDICDETADEVOPROV edicion,
                    CANTREVIDETADEVOPROV cantidad FROM DETADEVOPROV WHERE FOLIDETADEVOPROV=? AND STATDETADEVOPROV<>2""", (int(folio),)).fetchall()
                movement, sign = "CANCELACION DE DEVOLUCION PROVEEDOR", 1
                store = "DEVOLUCIONES" if str(header["FOLICOMPDEVOPROV"] or "").upper().startswith("D") else "BODEGA"
                party_table, party_id, balance = "suppliers", str(header["CLAVPROVDEVOPROV"]), number(header["TOTADEVOPROV"])

            resolved = []
            for line in lines:
                edition = db.execute("""SELECT e.id,e.stock,e.stock_returns,p.title FROM editions e
                    JOIN publications p ON p.id=e.publication_id WHERE p.code=? AND e.legacy_code=?""",
                    (str(line["revista"]).strip(), str(line["edicion"]).strip())).fetchone()
                if not edition: raise ValueError(f"No se encontró la edición {line['revista']}/{line['edicion']}")
                quantity = int(line["cantidad"] or 0) * sign
                available = edition["stock_returns"] if store=="DEVOLUCIONES" else edition["stock"]
                if quantity < 0 and available < -quantity:
                    raise ValueError(f"Existencia insuficiente para cancelar: {edition['title']}")
                resolved.append((edition["id"], quantity))
            cancellation_id = db.execute("INSERT INTO legacy_cancellations(category,folio,canceled_at,reason) VALUES(?,?,?,?)",
                (category, folio, date.today().isoformat(), body.get("reason", ""))).lastrowid
            for edition_id, quantity in resolved:
                column = "stock_returns" if store=="DEVOLUCIONES" else "stock"
                db.execute(f"UPDATE editions SET {column}={column}+? WHERE id=?", (quantity, edition_id))
                db.execute("INSERT INTO stock_ledger VALUES(NULL,?,?,?,?,?,?)",
                           (-cancellation_id, edition_id, store, quantity, movement, date.today().isoformat()))
            if balance:
                db.execute(f"UPDATE {party_table} SET balance=balance+? WHERE code=?", (balance, party_id))
        return jsonify({"ok": True, "id": cancellation_id, "lines": len(resolved)})
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/sales/<folio>/items")
def sale_items_for_cancellation(folio: str):
    """Muestra las partidas y cantidades que todavía pueden cancelarse."""
    with connection() as db:
        document = db.execute(
            """SELECT id,folio,document_date,party_code,party_name,sale_type,total,status
               FROM documents WHERE kind='VENTA' AND folio=?""",
            (folio.strip(),),
        ).fetchone()
        if not document:
            return jsonify({"error": "No existe una venta actual con ese folio"}), 404
        items = db.execute(
            """SELECT id,publication_code,edition_number,title,quantity,
                      COALESCE(cancelled_quantity,0) cancelled_quantity,
                      quantity-COALESCE(cancelled_quantity,0) available_quantity,
                      price,discount,tax,amount,
                      CASE WHEN quantity>0 THEN ROUND(amount*(quantity-COALESCE(cancelled_quantity,0))/quantity,2) ELSE 0 END available_amount
               FROM document_items WHERE document_id=? ORDER BY id""",
            (document["id"],),
        ).fetchall()
    return jsonify({
        "document": dict(document),
        "items": [dict(item) for item in items],
    })


@app.post("/api/sales/<folio>/cancel-items")
def cancel_sale_items(folio: str):
    """Cancela cantidades concretas sin eliminar ni alterar el historial original."""
    body = request.get_json(force=True)
    reason = str(body.get("reason", "")).strip()
    requested = body.get("items") or []
    if not reason:
        return jsonify({"error": "Escribe el motivo de la cancelación"}), 400
    if not requested:
        return jsonify({"error": "Selecciona por lo menos un producto"}), 400

    try:
        normalized = {}
        for selected in requested:
            item_id = int(selected.get("item_id") or 0)
            quantity = int(number(selected.get("quantity")))
            if item_id <= 0 or quantity <= 0:
                raise ValueError("Revisa el producto y la cantidad a cancelar")
            if item_id in normalized:
                raise ValueError("Un producto fue seleccionado más de una vez")
            normalized[item_id] = quantity

        with connection() as db:
            document = db.execute(
                """SELECT id,folio,document_date,party_code,party_name,sale_type,total,status
                   FROM documents WHERE kind='VENTA' AND folio=?""",
                (folio.strip(),),
            ).fetchone()
            if not document:
                raise ValueError("No existe una venta actual con ese folio")

            reductions = {"subtotal": 0.0, "discount": 0.0, "tax": 0.0, "total": 0.0}
            canceled_copies = 0
            for item_id, quantity in normalized.items():
                item = db.execute(
                    """SELECT * FROM document_items WHERE id=? AND document_id=?""",
                    (item_id, document["id"]),
                ).fetchone()
                if not item:
                    raise ValueError("Una partida no pertenece a la venta seleccionada")
                available = int(item["quantity"] or 0) - int(item["cancelled_quantity"] or 0)
                if quantity > available:
                    raise ValueError(
                        f"Sólo quedan {available} ejemplares disponibles de {item['title']}"
                    )

                subtotal = round(quantity * number(item["price"]), 2)
                discount = round(subtotal * number(item["discount"]) / 100, 2)
                taxable = subtotal - discount
                tax = round(taxable * number(item["tax"]) / 100, 2)
                total = round(taxable + tax, 2)
                reductions["subtotal"] += subtotal
                reductions["discount"] += discount
                reductions["tax"] += tax
                reductions["total"] += total
                canceled_copies += quantity

                db.execute(
                    "UPDATE document_items SET cancelled_quantity=cancelled_quantity+? WHERE id=?",
                    (quantity, item_id),
                )
                db.execute(
                    """INSERT INTO item_cancellations
                       (document_id,item_id,quantity,subtotal,discount,tax,total,reason,canceled_at)
                       VALUES(?,?,?,?,?,?,?,?,?)""",
                    (document["id"], item_id, quantity, subtotal, discount, tax, total,
                     reason, date.today().isoformat()),
                )
                remaining_to_restore = quantity
                usages = db.execute("""SELECT id,lot_id,quantity,COALESCE(restored_quantity,0) restored_quantity
                    FROM stock_lot_usage WHERE item_id=? AND quantity>COALESCE(restored_quantity,0)
                    ORDER BY id DESC""", (item_id,)).fetchall()
                for usage in usages:
                    restored = min(remaining_to_restore, int(usage["quantity"])-int(usage["restored_quantity"]))
                    if restored <= 0:
                        continue
                    db.execute("UPDATE stock_lot_usage SET restored_quantity=restored_quantity+? WHERE id=?", (restored, usage["id"]))
                    db.execute("UPDATE stock_lots SET available_quantity=available_quantity+? WHERE id=?", (restored, usage["lot_id"]))
                    remaining_to_restore -= restored
                    if remaining_to_restore == 0:
                        break
                db.execute("UPDATE editions SET stock=stock+? WHERE id=?", (quantity, item["edition_id"]))
                db.execute(
                    """INSERT INTO stock_ledger
                       (document_id,edition_id,store,quantity,movement,entry_date)
                       VALUES(?,?,'BODEGA',?,'CANCELACION DE PRODUCTO EN VENTA',?)""",
                    (document["id"], item["edition_id"], quantity, date.today().isoformat()),
                )

            for key in reductions:
                reductions[key] = round(reductions[key], 2)
            remaining = db.execute(
                """SELECT COALESCE(SUM(quantity-COALESCE(cancelled_quantity,0)),0)
                   FROM document_items WHERE document_id=?""",
                (document["id"],),
            ).fetchone()[0]
            db.execute(
                """UPDATE documents SET
                   subtotal=MAX(0,subtotal-?),discount=MAX(0,discount-?),
                   tax=MAX(0,tax-?),total=MAX(0,total-?),status=? WHERE id=?""",
                (reductions["subtotal"], reductions["discount"], reductions["tax"],
                 reductions["total"], 2 if remaining == 0 else 1, document["id"]),
            )

            if str(document["sale_type"]).strip().upper() == "CREDITO":
                customer = db.execute("SELECT id FROM customers WHERE code=?", (document["party_code"],)).fetchone()
                if not customer:
                    raise ValueError("No se encontró el cliente de la venta")
                db.execute("UPDATE customers SET balance=balance-? WHERE id=?", (reductions["total"], customer["id"]))
                db.execute(
                    """INSERT INTO accounts_receivable
                       (customer_id,account_type,document_id,charge,payment,entry_date,reference,status)
                       VALUES(?,2,?,0,?,?,?,1)""",
                    (customer["id"], document["id"], reductions["total"],
                     date.today().isoformat(), f"CANCELACION {document['folio']}"),
                )

            updated = db.execute("SELECT total,status FROM documents WHERE id=?", (document["id"],)).fetchone()
        return jsonify({
            "ok": True,
            "canceled_copies": canceled_copies,
            "reduced_total": reductions["total"],
            "document_total": round(number(updated["total"]), 2),
            "document_status": "CANCELADA" if updated["status"] == 2 else "PARCIAL",
        })
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/edition-lookup")
def edition_lookup():
    publication = request.args.get("publication", "").strip()
    number = request.args.get("edition", "").strip()
    with connection() as db:
        row = db.execute(
            """SELECT e.id, p.code publication_code, p.title, e.number, e.name, e.price,
                      e.customer_discount,e.stock, e.stock_returns, p.tax
               FROM editions e JOIN publications p ON p.id=e.publication_id
               WHERE p.code=? AND (e.number=? OR e.name=? OR e.id=?)
               ORDER BY e.id DESC LIMIT 1""",
            (publication, number, number, int(number) if number.isdigit() else -1),
        ).fetchone()
    if not row:
        return jsonify({"error": "No existe esa revista/edición"}), 404
    return jsonify(dict(row))


@app.get("/api/pre-return")
def supplier_pre_return():
    """Existencias del proveedor para cotejar sistema contra conteo físico."""
    supplier = request.args.get("supplier", "").strip()
    term = request.args.get("q", "").strip()
    if not supplier:
        return jsonify({"error": "Selecciona un proveedor"}), 400
    pattern = f"%{term}%"
    with connection() as db:
        rows = db.execute("""SELECT p.code Producto,p.title Revista,e.number Edicion,
            e.name Descripcion,e.stock Bodega,e.stock_returns Devoluciones,
            e.stock+e.stock_returns Total,COALESCE(s.name,'') Proveedor
            FROM editions e JOIN publications p ON p.id=e.publication_id
            LEFT JOIN suppliers s ON s.id=COALESCE(e.supplier_id,p.supplier_id)
            WHERE CAST(COALESCE(e.supplier_id,p.supplier_id) AS TEXT)=?
              AND (p.code LIKE ? OR p.title LIKE ? OR e.number LIKE ? OR e.name LIKE ?)
              AND e.active=1 ORDER BY p.title,e.number""",
            (supplier, pattern, pattern, pattern, pattern)).fetchall()
    result = [dict(row) for row in rows]
    return jsonify({"columns": ["Producto", "Revista", "Edicion", "Descripcion", "Bodega", "Devoluciones", "Total", "Proveedor"],
                    "rows": result, "count": len(result),
                    "totals": {"Bodega": sum(number(x["Bodega"]) for x in result),
                               "Devoluciones": sum(number(x["Devoluciones"]) for x in result),
                               "Total": sum(number(x["Total"]) for x in result)}})


@app.get("/api/orders/<int:order_id>/detail")
def order_detail(order_id: int):
    statuses = {1: "Pendiente", 2: "Cancelado", 4: "Preparado para reparto", 6: "Facturado o entregado"}
    with connection() as db:
        order = db.execute("""SELECT o.id,o.order_date,o.purchase_id,o.status,c.code customer_code,c.name customer
            FROM orders o JOIN customers c ON c.id=o.customer_id WHERE o.id=?""", (order_id,)).fetchone()
        items = db.execute("""SELECT p.code product_code,p.title,e.number edition,i.quantity
            FROM order_items i JOIN publications p ON p.id=i.publication_id
            JOIN editions e ON e.id=i.edition_id WHERE i.order_id=? ORDER BY p.title,e.number""", (order_id,)).fetchall() if order else []
    if not order and find_legacy_database() is not None:
        with legacy_connection() as old:
            order = old.execute("""SELECT P.FOLIPEDI id,substr(P.FECHPEDI,1,10) order_date,
                P.FOLICOMPPEDI purchase_id,P.STATPEDI status,P.CLAVCLIEPEDI customer_code,C.NOMBCLIE customer
                FROM PEDIDOS P JOIN CLIENTES C ON C.CLAVCLIE=P.CLAVCLIEPEDI WHERE P.FOLIPEDI=?""", (order_id,)).fetchone()
            items = old.execute("""SELECT D.CLAVREVIDETAPEDI product_code,R.TITUREVI title,
                D.CLAVEDICDETAPEDI edition,D.CANTDETAPEDI quantity FROM DETAPEDI D
                LEFT JOIN REVISTAS R ON R.CLAVREVI=D.CLAVREVIDETAPEDI WHERE D.FOLIDETAPEDI=?""", (order_id,)).fetchall() if order else []
    if not order:
        return jsonify({"error": "El pedido no existe"}), 404
    header = dict(order)
    header["status_name"] = statuses.get(int(header["status"] or 0), f"Estado {header['status']}")
    return jsonify({"order": header, "items": [dict(item) for item in items]})


@app.get("/api/sales-for-cancellation")
def sales_for_cancellation():
    start = request.args.get("start", "1900-01-01")
    end = request.args.get("end", "2999-12-31")
    term = request.args.get("q", "").strip()
    pattern = f"%{term}%"
    with connection() as db:
        rows = db.execute("""SELECT d.folio,d.document_date,d.party_code,d.party_name,d.sale_type,d.total,d.status,
            SUM(i.quantity) sold_quantity,SUM(COALESCE(i.cancelled_quantity,0)) cancelled_quantity,
            SUM(i.quantity-COALESCE(i.cancelled_quantity,0)) available_quantity
            FROM documents d JOIN document_items i ON i.document_id=d.id
            WHERE d.kind='VENTA' AND d.document_date BETWEEN ? AND ?
              AND (d.folio LIKE ? OR d.party_code LIKE ? OR d.party_name LIKE ?)
            GROUP BY d.id ORDER BY d.document_date DESC,d.id DESC LIMIT 1000""",
            (start, end, pattern, pattern, pattern)).fetchall()
    return jsonify([dict(row) for row in rows])


@app.get("/api/barcode-lookup")
def barcode_lookup():
    barcode = request.args.get("barcode", "").strip()
    if not barcode:
        return jsonify({"error": "Escribe o escanea un código de barras"}), 400
    with connection() as db:
        row = db.execute(
            """SELECT e.id, p.code publication_code, p.title, e.number, e.name, e.barcode,
                      e.price, e.customer_discount,e.stock, e.stock_returns, e.reserved, p.tax
               FROM editions e JOIN publications p ON p.id=e.publication_id
               WHERE e.active=1 AND p.active=1 AND e.barcode=?
               ORDER BY e.arrival_date DESC, e.id DESC LIMIT 1""", (barcode,)
        ).fetchone()
        if not row:
            row = db.execute(
                """SELECT e.id, p.code publication_code, p.title, e.number, e.name, p.barcode barcode,
                          e.price, e.customer_discount,e.stock, e.stock_returns, e.reserved, p.tax
                   FROM publications p JOIN editions e ON e.publication_id=p.id
                   WHERE p.barcode=? AND p.active=1 AND e.active=1
                   ORDER BY e.arrival_date DESC,e.id DESC LIMIT 1""", (barcode,)
            ).fetchone()
    if not row:
        return jsonify({"error": "No hay un producto activo con ese código de barras"}), 404
    return jsonify(dict(row))


@app.get("/api/party-lookup")
def party_lookup():
    kind = request.args.get("kind", "customer")
    code = request.args.get("code", "").strip()
    table = "suppliers" if kind == "supplier" else "customers"
    with connection() as db:
        row = db.execute(f"SELECT id,code,name,balance,discount,active FROM {table} WHERE code=?", (code,)).fetchone()
    if not row or not row["active"]:
        return jsonify({"error": "No existe una cuenta activa con esa clave"}), 404
    return jsonify(dict(row))


FOLIO_PREFIXES = {
    "COMPRA": "COM", "VENTA": "VEN", "DEVOLUCION DE CLIENTE": "DCL",
    "DEVOLUCION EXTEMPORANEA": "DEX", "DEVOLUCION A PROVEEDOR": "DPR", "TRASPASO": "TRA",
}


def next_folio(db: sqlite3.Connection, kind: str, commit: bool = True) -> str:
    prefix = FOLIO_PREFIXES.get(kind, "MOV")
    current = db.execute("SELECT current_value FROM folio_sequences WHERE kind=?", (kind,)).fetchone()
    value = (current["current_value"] if current else 0) + 1
    if commit:
        db.execute("INSERT INTO folio_sequences(kind,current_value) VALUES(?,?) ON CONFLICT(kind) DO UPDATE SET current_value=excluded.current_value", (kind, value))
    return f"{prefix}-{value:06d}"


@app.get("/api/next-folio")
def preview_folio():
    kind = request.args.get("kind", "").strip().upper()
    if kind not in FOLIO_PREFIXES:
        return jsonify({"error": "Tipo de operación inválido"}), 400
    with connection() as db:
        return jsonify({"folio": next_folio(db, kind, commit=False)})


@app.post("/api/products")
def save_product():
    body = request.get_json(force=True)
    code = str(body.get("code", "")).strip()
    title = str(body.get("title", "")).strip()
    barcode = str(body.get("barcode", "")).strip()
    edition_number = str(body.get("edition_number", "")).strip()
    existing_edition_id = int(number(body.get("existing_edition_id")))
    supplier_id = clean_reference(body.get("supplier_id"))
    if not code or not title or not edition_number:
        return jsonify({"error": "Clave, nombre y edición son obligatorios"}), 400
    if not barcode and not existing_edition_id:
        return jsonify({"error": "El código de barras es obligatorio para una edición nueva"}), 400
    try:
        with connection() as db:
            if barcode:
                duplicate = db.execute(
                    """SELECT p.title FROM editions e JOIN publications p ON p.id=e.publication_id
                       WHERE e.barcode=? AND e.id<>? LIMIT 1""",
                    (barcode, existing_edition_id),
                ).fetchone()
                if duplicate:
                    raise ValueError(f"El código de barras ya pertenece a {duplicate['title']}")
            publication = db.execute("SELECT id,title FROM publications WHERE code=?", (code,)).fetchone()
            if publication:
                if publication["title"].strip().upper() != title.upper():
                    raise ValueError("La clave ya pertenece a otra publicación")
                publication_id = publication["id"]
            else:
                publication_id = db.execute(
                    "INSERT INTO publications(code,title,supplier_id,barcode,tax,active) VALUES(?,?,?,?,?,1)",
                    (code, title, supplier_id, barcode, number(body.get("tax"))),
                ).lastrowid
            initial_stock = int(number(body.get("initial_stock")))
            if existing_edition_id:
                existing = db.execute("SELECT id,publication_id,barcode FROM editions WHERE id=?", (existing_edition_id,)).fetchone()
                if not existing or existing["publication_id"] != publication_id:
                    raise ValueError("La edición seleccionada no pertenece al producto")
                edition_id = existing_edition_id
                db.execute("""UPDATE editions SET stock=stock+?,price=?,customer_discount=?,
                    supplier_id=COALESCE(?,supplier_id),active=1 WHERE id=?""",
                    (initial_stock, number(body.get("price")), number(body.get("customer_discount")), supplier_id, edition_id))
            else:
                edition_id = db.execute(
                    """INSERT INTO editions(publication_id,legacy_code,number,name,barcode,arrival_date,return_deadline,
                       price,stock,stock_returns,reserved,active,customer_discount,supplier_id)
                       VALUES(?,?,?,?,?,?,?,?,?,0,0,1,?,?)""",
                    (publication_id, edition_number, edition_number, str(body.get("edition_name", "")).strip(), barcode,
                     str(body.get("arrival_date", date.today().isoformat())), str(body.get("return_deadline", "")),
                     number(body.get("price")), initial_stock, number(body.get("customer_discount")), supplier_id),
                ).lastrowid
            if initial_stock:
                db.execute("INSERT INTO stock_ledger(document_id,edition_id,store,quantity,movement,entry_date) VALUES(0,?,?,?,?,?)",
                           (edition_id, "BODEGA", initial_stock, "EXISTENCIA INICIAL", date.today().isoformat()))
                lot_code = str(body.get("lot_code") or f"ALTA-{date.today().isoformat()}-{edition_id}").strip()
                db.execute("""INSERT INTO stock_lots(document_id,edition_id,supplier_id,lot_code,
                    received_quantity,available_quantity,received_date) VALUES(NULL,?,?,?,?,?,?)""",
                    (edition_id, supplier_id, lot_code, initial_stock, initial_stock, date.today().isoformat()))
        return jsonify({"ok": True, "publication_id": publication_id, "edition_id": edition_id})
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify({"error": str(exc)}), 409


def number(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


@app.post("/api/documents")
def save_document():
    body = request.get_json(force=True)
    kind = str(body.get("kind", "")).strip().upper()
    items = body.get("items") or []
    if not kind or not items:
        return jsonify({"error": "La operación requiere al menos una partida"}), 400

    supported = {
        "COMPRA", "VENTA", "DEVOLUCION DE CLIENTE", "DEVOLUCION EXTEMPORANEA",
        "DEVOLUCION A PROVEEDOR", "TRASPASO"
    }
    if kind not in supported:
        return jsonify({"error": "Este módulo aún requiere seleccionar el documento original"}), 400

    try:
        with connection() as db:
            party_code = str(body.get("party_code", "")).strip()
            party_name = ""
            if kind != "TRASPASO":
                party_table = "suppliers" if kind in {"COMPRA", "DEVOLUCION A PROVEEDOR"} else "customers"
                party = db.execute(f"SELECT name,active FROM {party_table} WHERE code=?", (party_code,)).fetchone()
                if not party or not party["active"]:
                    raise ValueError("Selecciona un cliente o proveedor activo")
                party_name = party["name"]
            normalized = []
            subtotal = discount_total = tax_total = total = 0.0
            for item in items:
                edition_id = int(item.get("edition_id") or 0)
                quantity = int(number(item.get("quantity")))
                if edition_id <= 0 or quantity <= 0:
                    raise ValueError("Revista, edición y cantidad son obligatorias")
                edition = db.execute(
                    """SELECT e.id,e.number,e.price,e.stock,e.stock_returns,p.code,p.title,p.tax
                       FROM editions e JOIN publications p ON p.id=e.publication_id WHERE e.id=?""",
                    (edition_id,),
                ).fetchone()
                if not edition:
                    raise ValueError("Una edición seleccionada ya no existe")
                price = number(item.get("price"), edition["price"])
                discount = number(item.get("discount"))
                if price < 0 or discount < 0 or discount > 100:
                    raise ValueError("Revisa el precio y el descuento de las partidas")
                base = quantity * price
                discounted = base * (1 - discount / 100)
                tax_rate = number(edition["tax"])
                tax_amount = discounted * tax_rate / 100
                amount = discounted + tax_amount
                subtotal += base
                discount_total += base - discounted
                tax_total += tax_amount
                total += amount
                normalized.append((edition, quantity, price, discount, tax_rate, amount, str(item.get("lot_code") or "").strip()))

            folio = next_folio(db, kind)
            cursor = db.execute(
                """INSERT INTO documents
                (kind,folio,document_date,party_code,party_name,sale_type,source_store,destination_store,
                 subtotal,discount,tax,total,status,notes,return_category) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?)""",
                (kind, folio, str(body.get("operation_date", date.today().isoformat())),
                 party_code, party_name,
                 str(body.get("sale_type", "")), str(body.get("source_store", "")),
                 str(body.get("destination_store", "")), subtotal, discount_total, tax_total, total,
                 str(body.get("notes", "")), str(body.get("return_category", ""))),
            )
            document_id = cursor.lastrowid

            for edition, quantity, price, discount, tax_rate, amount, requested_lot in normalized:
                item_id = db.execute(
                    """INSERT INTO document_items
                    (document_id,edition_id,publication_code,edition_number,title,quantity,price,discount,tax,amount)
                    VALUES (?,?,?,?,?,?,?,?,?,?)""",
                    (document_id, edition["id"], edition["code"], edition["number"], edition["title"],
                     quantity, price, discount, tax_rate, amount),
                ).lastrowid
                movements = []
                if kind == "COMPRA":
                    movements = [("BODEGA", quantity, "COMPRA")]
                elif kind == "VENTA":
                    if edition["stock"] < quantity:
                        raise ValueError(f"Existencia insuficiente de {edition['title']}: {edition['stock']}")
                    movements = [("BODEGA", -quantity, "VENTA")]
                elif kind in {"DEVOLUCION DE CLIENTE", "DEVOLUCION EXTEMPORANEA"}:
                    movements = [("DEVOLUCIONES", quantity, kind)]
                elif kind == "DEVOLUCION A PROVEEDOR":
                    source = str(body.get("source_store", "BODEGA")).upper()
                    available = edition["stock_returns"] if source == "DEVOLUCIONES" else edition["stock"]
                    if available < quantity:
                        raise ValueError(f"Existencia insuficiente de {edition['title']} en {source}")
                    movements = [(source, -quantity, kind)]
                elif kind == "TRASPASO":
                    source = str(body.get("source_store", "BODEGA")).upper()
                    destination = str(body.get("destination_store", "DEVOLUCIONES")).upper()
                    if source == destination:
                        raise ValueError("El origen y el destino deben ser diferentes")
                    available = edition["stock_returns"] if source == "DEVOLUCIONES" else edition["stock"]
                    if available < quantity:
                        raise ValueError(f"Existencia insuficiente de {edition['title']} en {source}")
                    movements = [(source, -quantity, "SALIDA TRASPASO"), (destination, quantity, "ENTRADA TRASPASO")]

                for store, movement_quantity, movement in movements:
                    column = "stock_returns" if store == "DEVOLUCIONES" else "stock"
                    db.execute(f"UPDATE editions SET {column}={column}+? WHERE id=?", (movement_quantity, edition["id"]))
                    db.execute(
                        "INSERT INTO stock_ledger(document_id,edition_id,store,quantity,movement,entry_date) VALUES(?,?,?,?,?,?)",
                        (document_id, edition["id"], store, movement_quantity, movement, body.get("operation_date", date.today().isoformat())),
                    )
                if kind == "COMPRA":
                    supplier = db.execute("SELECT id FROM suppliers WHERE code=?", (party_code,)).fetchone()
                    lot_code = requested_lot or f"{folio}-{edition['id']}"
                    db.execute("""INSERT INTO stock_lots(document_id,edition_id,supplier_id,lot_code,
                        received_quantity,available_quantity,received_date) VALUES(?,?,?,?,?,?,?)""",
                        (document_id, edition["id"], supplier["id"] if supplier else None, lot_code,
                         quantity, quantity, body.get("operation_date", date.today().isoformat())))
                    db.execute("UPDATE editions SET supplier_id=COALESCE(supplier_id,?) WHERE id=?",
                               (supplier["id"] if supplier else None, edition["id"]))
                elif kind == "VENTA":
                    remaining_to_assign = quantity
                    lots = db.execute("""SELECT id,available_quantity FROM stock_lots
                        WHERE edition_id=? AND available_quantity>0 ORDER BY received_date,id""", (edition["id"],)).fetchall()
                    for lot in lots:
                        used = min(remaining_to_assign, int(lot["available_quantity"] or 0))
                        if used <= 0:
                            continue
                        db.execute("UPDATE stock_lots SET available_quantity=available_quantity-? WHERE id=?", (used, lot["id"]))
                        db.execute("INSERT INTO stock_lot_usage(item_id,lot_id,quantity) VALUES(?,?,?)", (item_id, lot["id"], used))
                        remaining_to_assign -= used
                        if remaining_to_assign == 0:
                            break

            if kind == "VENTA" and str(body.get("sale_type", "CONTADO")).upper() == "CREDITO":
                customer = db.execute("SELECT id FROM customers WHERE code=?", (str(body.get("party_code", "")),)).fetchone()
                if not customer:
                    raise ValueError("El cliente no existe")
                db.execute("UPDATE customers SET balance=balance+? WHERE id=?", (total, customer["id"]))
                db.execute(
                    """INSERT INTO accounts_receivable
                    (customer_id,account_type,document_id,charge,payment,entry_date,reference,status)
                    VALUES(?,1,?,?,0,?,?,1)""",
                    (customer["id"], document_id, total, body.get("operation_date", date.today().isoformat()), folio),
                )
            if kind == "COMPRA":
                supplier = db.execute("SELECT id FROM suppliers WHERE code=?", (str(body.get("party_code", "")),)).fetchone()
                if not supplier:
                    raise ValueError("El proveedor no existe")
                db.execute("UPDATE suppliers SET balance=balance+? WHERE id=?", (total, supplier["id"]))
                db.execute(
                    """INSERT INTO accounts_payable
                    (supplier_id,account_type,document_id,amount,balance,entry_date,reference,status)
                    VALUES(?,1,?,?,?,?,?,1)""",
                    (supplier["id"], document_id, total, total, body.get("operation_date", date.today().isoformat()), folio),
                )
        return jsonify({"ok": True, "id": document_id, "folio": folio, "total": round(total, 2)})
    except (ValueError, sqlite3.IntegrityError) as exc:
        return jsonify({"error": str(exc)}), 400


@app.get("/api/returns-report")
def returns_report():
    return_type = request.args.get("type", "customer")
    start = request.args.get("start", "1900-01-01")
    end = request.args.get("end", "2999-12-31")
    search = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    supplier = request.args.get("supplier", "").strip()
    kinds = ["DEVOLUCION A PROVEEDOR"] if return_type == "supplier" else ["DEVOLUCION DE CLIENTE", "DEVOLUCION EXTEMPORANEA"]
    placeholders = ",".join("?" for _ in kinds)
    sql = f"""SELECT d.id,d.folio Folio,d.document_date Fecha,d.party_code Clave,d.party_name Nombre,
        d.return_category Categoria,d.notes Notas,d.source_store Almacen,i.publication_code Publicacion,
        i.title Revista,i.edition_number Edicion,i.quantity Cantidad,i.amount Importe,d.status Estado
        FROM documents d JOIN document_items i ON i.document_id=d.id
        WHERE d.kind IN ({placeholders}) AND d.document_date BETWEEN ? AND ?"""
    params = [*kinds, start, end]
    if search:
        sql += " AND (d.folio LIKE ? OR d.party_code LIKE ? OR d.party_name LIKE ? OR i.publication_code LIKE ? OR i.title LIKE ? OR d.notes LIKE ?)"
        params.extend([f"%{search}%"] * 6)
    if category:
        sql += " AND d.return_category=?"; params.append(category)
    supplier_code = ""
    if supplier and return_type == "supplier":
        with connection() as lookup_db:
            found_supplier = lookup_db.execute("SELECT code FROM suppliers WHERE id=?", (supplier,)).fetchone()
        supplier_code = found_supplier["code"] if found_supplier else supplier
        sql += " AND d.party_code=?"; params.append(supplier_code)
    sql += " ORDER BY d.document_date DESC,d.id DESC"
    with connection() as db:
        rows = [dict(row) for row in db.execute(sql, params).fetchall()]
    if find_legacy_database() is not None:
        if return_type == "supplier":
            legacy_sql = """SELECT D.FOLIDEVOPROV Folio,substr(D.FECHDEVOPROV,1,10) Fecha,
                D.CLAVPROVDEVOPROV Clave,P.NOMBPROV Nombre,'HISTÓRICA' Categoria,'' Notas,
                CASE WHEN COALESCE(D.FOLICOMPDEVOPROV,'') LIKE 'D%' THEN 'DEVOLUCIONES' ELSE 'BODEGA' END Almacen,
                X.CLAVREVIDETADEVOPROV Publicacion,R.TITUREVI Revista,X.CLAVEDICDETADEVOPROV Edicion,
                X.CANTREVIDETADEVOPROV Cantidad,X.IMPODETADEVOPROV Importe,D.STATDEVOPROV Estado
                FROM DEVOPROV D JOIN PROVEEDORES P ON P.CLAVPROV=D.CLAVPROVDEVOPROV
                JOIN DETADEVOPROV X ON X.FOLIDETADEVOPROV=D.FOLIDEVOPROV
                LEFT JOIN REVISTAS R ON R.CLAVREVI=X.CLAVREVIDETADEVOPROV
                WHERE substr(D.FECHDEVOPROV,1,10) BETWEEN ? AND ?"""
        else:
            legacy_sql = """SELECT D.FOLIDEVOCLIE Folio,substr(D.FECHDEVOCLIE,1,10) Fecha,
                D.CLAVCLIEDEVOCLIE Clave,C.NOMBCLIE Nombre,D.TIPODEVOCLIE Categoria,'' Notas,
                'DEVOLUCIONES' Almacen,X.CLAVREVIDETADEVOCLIE Publicacion,R.TITUREVI Revista,
                X.CLAVEDICDETADEVOCLIE Edicion,X.CANTREVIDETADEVOCLIE Cantidad,
                X.IMPOREVIDETADEVOCLIE Importe,D.STATDEVOCLIE Estado
                FROM DEVOCLIE D JOIN CLIENTES C ON C.CLAVCLIE=D.CLAVCLIEDEVOCLIE
                JOIN DETADEVOCLIE X ON X.FOLIDETADEVOCLIE=D.FOLIDEVOCLIE
                LEFT JOIN REVISTAS R ON R.CLAVREVI=X.CLAVREVIDETADEVOCLIE
                WHERE substr(D.FECHDEVOCLIE,1,10) BETWEEN ? AND ?"""
        legacy_params = [start, end]
        if supplier_code and return_type == "supplier":
            legacy_sql += " AND D.CLAVPROVDEVOPROV=?"; legacy_params.append(supplier_code)
        with legacy_connection() as old:
            rows.extend(dict(row) for row in old.execute(legacy_sql, legacy_params).fetchall())
    if search:
        needle = search.casefold()
        rows = [row for row in rows if any(needle in str(value or "").casefold() for value in row.values())]
    if category:
        rows = [row for row in rows if str(row.get("Categoria", "")).upper() == category.upper()]
    rows.sort(key=lambda row: (str(row.get("Fecha", "")), str(row.get("Folio", ""))), reverse=True)
    return jsonify({"rows": rows, "count": len(rows), "total": round(sum(number(row["Importe"]) for row in rows), 2),
                    "historial_disponible": find_legacy_database() is not None})


@app.get("/print/documents/<int:document_id>")
def print_document(document_id: int):
    with connection() as db:
        document = db.execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
        if not document:
            return "Documento inexistente", 404
        items = db.execute("""SELECT *,quantity-COALESCE(cancelled_quantity,0) current_quantity,
            CASE WHEN quantity>0 THEN amount*(quantity-COALESCE(cancelled_quantity,0))/quantity ELSE 0 END current_amount
            FROM document_items WHERE document_id=? ORDER BY id""", (document_id,)).fetchall()
        settings = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings")}
    return render_template("ticket.html", document=document, items=items, settings=settings)


@app.get("/print/routes/<int:route_id>")
def print_route(route_id: int):
    with connection() as db:
        route = db.execute("""SELECT r.*,e.name employee FROM routes r LEFT JOIN employees e ON e.id=r.employee_id
            WHERE r.id=?""", (route_id,)).fetchone()
        if not route:
            return "Ruta inexistente", 404
        customers = db.execute("""SELECT c.code,c.name,c.address,c.city,c.phone,c.classification,c.distribution_order,
            COALESCE(SUM(k.quantity),0) copies FROM customers c LEFT JOIN packages k ON k.customer_id=c.id AND k.active=1
            WHERE c.route_id=? AND c.active=1 GROUP BY c.id ORDER BY c.distribution_order,c.name""", (route_id,)).fetchall()
        settings = {row["key"]: row["value"] for row in db.execute("SELECT key,value FROM settings")}
    return render_template("route_print.html", route=route, customers=customers, settings=settings, print_date=date.today().isoformat())


@app.post("/api/documents/<int:document_id>/generate-orders")
def generate_orders(document_id: int):
    with connection() as db:
        document = db.execute("SELECT * FROM documents WHERE id=? AND kind='COMPRA' AND status=1", (document_id,)).fetchone()
        if not document:
            return jsonify({"error": "No existe una compra activa con ese folio interno"}), 404
        if db.execute("SELECT 1 FROM orders WHERE purchase_id=?", (-document_id,)).fetchone():
            return jsonify({"error": "Los pedidos de esta compra ya fueron generados"}), 409
        order_ids = {}
        allocated_total = 0
        for line in db.execute("""SELECT i.*,e.publication_id FROM document_items i
                                  JOIN editions e ON e.id=i.edition_id WHERE i.document_id=?""", (document_id,)).fetchall():
            remaining = int(line["quantity"])
            packages = db.execute("""SELECT k.*,c.priority,c.distribution_order FROM packages k
                JOIN customers c ON c.id=k.customer_id WHERE k.publication_id=? AND k.active=1 AND c.active=1
                ORDER BY c.priority,c.distribution_order,c.id""", (line["publication_id"],)).fetchall()
            for package in packages:
                quantity = min(int(package["quantity"]), remaining)
                if quantity <= 0: continue
                customer_id = package["customer_id"]
                if customer_id not in order_ids:
                    order_id = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM orders").fetchone()[0]
                    db.execute("INSERT INTO orders VALUES(?,?,?,?,2)",
                               (order_id, customer_id, document["document_date"], -document_id))
                    order_ids[customer_id] = order_id
                item_id = db.execute("SELECT COALESCE(MAX(id),0)+1 FROM order_items").fetchone()[0]
                db.execute("INSERT INTO order_items VALUES(?,?,?,?,?)",
                           (item_id, order_ids[customer_id], line["publication_id"], line["edition_id"], quantity))
                db.execute("UPDATE editions SET reserved=reserved+? WHERE id=?", (quantity, line["edition_id"]))
                remaining -= quantity; allocated_total += quantity
                if remaining == 0: break
    return jsonify({"ok": True, "orders": len(order_ids), "copies": allocated_total})


@app.get("/api/reports/<slug>")
def report(slug: str):
    start = request.args.get("start", "1900-01-01")
    end = request.args.get("end", "2999-12-31")
    code = request.args.get("code", "").strip()
    limit = min(max(int(request.args.get("limit", 1000)), 1), 10000)
    if slug == "inventory":
        pattern = f"%{code}%"
        with connection() as db:
            result = [dict(row) for row in db.execute("""SELECT p.code Revista,p.title Titulo,
                COALESCE(s.name,'Sin proveedor') Proveedor,e.number Edicion,e.name Nombre,e.price Precio,
                e.stock Bodega,e.stock_returns Devoluciones,(e.stock+e.stock_returns) Total
                FROM editions e JOIN publications p ON p.id=e.publication_id
                LEFT JOIN suppliers s ON s.id=COALESCE(e.supplier_id,p.supplier_id)
                WHERE e.active=1 AND p.active=1
                  AND (?='' OR p.code LIKE ? OR p.title LIKE ? OR s.name LIKE ? OR e.number LIKE ? OR e.name LIKE ?)
                ORDER BY p.title,e.arrival_date DESC,e.id DESC LIMIT ?""",
                (code, pattern, pattern, pattern, pattern, pattern, limit)).fetchall()]
        columns = ["Revista", "Titulo", "Proveedor", "Edicion", "Nombre", "Precio", "Bodega", "Devoluciones", "Total"]
        totals = {name: round(sum(number(row.get(name)) for row in result), 2) for name in ["Bodega", "Devoluciones", "Total"]}
        return jsonify({"columns": columns, "rows": result, "totals": totals, "count": len(result)})
    reports = {
        "purchases": ("""SELECT F.FOLIINTEFACTCOMP Folio,F.FOLIFACTCOMP Factura,
            substr(F.FECHENTRFACTCOMP,1,10) Fecha,F.CLAVPROVFACTCOMP Clave,P.NOMBPROV Proveedor,
            F.EXENFACTCOMP Exento,F.GRABFACTCOMP Gravado,F.IVAFACTCOMP IVA,F.TOTAFACTCOMP Total,
            CASE F.STATFACTCOMP WHEN 2 THEN 'CANCELADA' ELSE 'ACTIVA' END Estado
            FROM FACTCOMP F JOIN PROVEEDORES P ON P.CLAVPROV=F.CLAVPROVFACTCOMP
            WHERE substr(F.FECHENTRFACTCOMP,1,10) BETWEEN ? AND ?""", "F.CLAVPROVFACTCOMP", "F.FECHENTRFACTCOMP DESC"),
        "sales": ("""SELECT F.FOLIFACTVENT Folio,substr(F.FECHFACTVENT,1,10) Fecha,
            F.CLAVCLIEFACTVENT Clave,C.NOMBCLIE Cliente,F.TIPOVENTFACTVENT Tipo,
            F.EXENFACTVENT Exento,F.GRABFACTVENT Gravado,F.IVAFACTVENT IVA,F.TOTAFACTVENT Total,
            CASE F.STATFACTVENT WHEN 2 THEN 'CANCELADA' ELSE 'ACTIVA' END Estado
            FROM FACTVENT F JOIN CLIENTES C ON C.CLAVCLIE=F.CLAVCLIEFACTVENT
            WHERE substr(F.FECHFACTVENT,1,10) BETWEEN ? AND ?""", "F.CLAVCLIEFACTVENT", "F.FECHFACTVENT DESC"),
        "customer-returns": ("""SELECT D.FOLIDEVOCLIE Folio,substr(D.FECHDEVOCLIE,1,10) Fecha,
            D.CLAVCLIEDEVOCLIE Clave,C.NOMBCLIE Cliente,D.TIPODEVOCLIE Tipo,D.TOTADEVOCLIE Total,
            CASE D.STATDEVOCLIE WHEN 2 THEN 'CANCELADA' ELSE 'ACTIVA' END Estado
            FROM DEVOCLIE D JOIN CLIENTES C ON C.CLAVCLIE=D.CLAVCLIEDEVOCLIE
            WHERE substr(D.FECHDEVOCLIE,1,10) BETWEEN ? AND ?""", "D.CLAVCLIEDEVOCLIE", "D.FECHDEVOCLIE DESC"),
        "supplier-returns": ("""SELECT D.FOLIDEVOPROV Folio,D.FOLICOMPDEVOPROV Referencia,
            substr(D.FECHDEVOPROV,1,10) Fecha,D.CLAVPROVDEVOPROV Clave,P.NOMBPROV Proveedor,
            D.TOTADEVOPROV Total,D.STATDEVOPROV Estado
            FROM DEVOPROV D JOIN PROVEEDORES P ON P.CLAVPROV=D.CLAVPROVDEVOPROV
            WHERE substr(D.FECHDEVOPROV,1,10) BETWEEN ? AND ?""", "D.CLAVPROVDEVOPROV", "D.FECHDEVOPROV DESC"),
        "receivables": ("""SELECT X.NOCUENCOBR Movimiento,substr(X.FECHENTRCUENCOBR,1,10) Fecha,
            X.CLAVCLIECUENCOBR Clave,C.NOMBCLIE Cliente,T.NOMBCUEN Concepto,X.DOCUCUENCOBR Documento,
            X.CARGCUENCOBR Cargo,X.ABONCUENCOBR Abono,X.REFECUENCOBR Referencia
            FROM CUENXCOBR X JOIN CLIENTES C ON C.CLAVCLIE=X.CLAVCLIECUENCOBR
            JOIN CUENTAS T ON T.CLAVCUEN=X.CLAVCUENCUENCOBR
            WHERE X.STATCUENCOBR<>2 AND substr(X.FECHENTRCUENCOBR,1,10) BETWEEN ? AND ?""", "X.CLAVCLIECUENCOBR", "X.FECHENTRCUENCOBR DESC"),
        "payables": ("""SELECT X.FOLICUENPORPAGA Movimiento,substr(X.FECHENTRCUENPORPAGA,1,10) Fecha,
            X.CLAVPROVCUENPORPAGA Clave,P.NOMBPROV Proveedor,T.NOMBCUEN Concepto,
            X.NUMEDOCUCUENPORPAGA Documento,X.CANTCUENPORPAGA Importe,X.SALDCUENPORPAGA Saldo
            FROM CUENPORPAGA X JOIN PROVEEDORES P ON P.CLAVPROV=X.CLAVPROVCUENPORPAGA
            JOIN CUENTAS T ON T.CLAVCUEN=X.CLAVCUENCUENPORPAGA
            WHERE X.STATCUENPORPAGA<>2 AND substr(X.FECHENTRCUENPORPAGA,1,10) BETWEEN ? AND ?""", "X.CLAVPROVCUENPORPAGA", "X.FECHENTRCUENPORPAGA DESC"),
        "cash": ("""SELECT R.NOPARTCAJAREGI Movimiento,substr(R.FECHCAJAREGI,1,10) Fecha,
            R.CLAVCLIECAJAREGI Clave,C.NOMBCLIE Cliente,R.TOTACOBRCAJAREGI Cobrado,
            R.EFECCAJAREGI Efectivo,R.CAMBCAJAREGI Cambio,R.RETICAJAREGI Retiro,R.OBSEVALECAJAREGI Observaciones
            FROM CAJAREGI R JOIN CLIENTES C ON C.CLAVCLIE=R.CLAVCLIECAJAREGI
            WHERE R.STATCAJAREGI<>2 AND substr(R.FECHCAJAREGI,1,10) BETWEEN ? AND ?""", "R.CLAVCLIECAJAREGI", "R.FECHCAJAREGI DESC"),
        "orders": ("""SELECT P.FOLIPEDI Folio,substr(P.FECHPEDI,1,10) Fecha,P.CLAVCLIEPEDI Clave,
            C.NOMBCLIE Cliente,P.FOLICOMPPEDI Compra,P.STATPEDI Estado,
            COALESCE(SUM(D.CANTDETAPEDI),0) Revistas
            FROM PEDIDOS P JOIN CLIENTES C ON C.CLAVCLIE=P.CLAVCLIEPEDI
            LEFT JOIN DETAPEDI D ON D.FOLIDETAPEDI=P.FOLIPEDI
            WHERE substr(P.FECHPEDI,1,10) BETWEEN ? AND ?""", "P.CLAVCLIEPEDI", "P.FECHPEDI DESC", " GROUP BY P.FOLIPEDI"),
        "distribution": ("""SELECT P.CLAVCLIEPAQU Clave,C.NOMBCLIE Cliente,C.RUTACLIE Ruta,
            P.CLAVREVIPAQU Revista,R.TITUREVI Titulo,P.CANTREVIPAQU Cantidad,
            substr(P.FECHREVIREPA,1,10) Fecha
            FROM PAQUETES P JOIN CLIENTES C ON C.CLAVCLIE=P.CLAVCLIEPAQU
            JOIN REVISTAS R ON R.CLAVREVI=P.CLAVREVIPAQU
            WHERE P.STATREVIPAQU<>2 AND substr(COALESCE(P.FECHREVIREPA,'2999-01-01'),1,10) BETWEEN ? AND ?""", "P.CLAVCLIEPAQU", "C.RUTACLIE,P.CLAVCLIEPAQU,R.TITUREVI"),
        "inventory": ("""SELECT X.CLAVREVIEXIS Revista,R.TITUREVI Titulo,R.CLAVPROVREVI ClaveProveedor,
            P.NOMBPROV Proveedor,X.CLAVEDICEXIS Edicion,
            X.NUMEEDICEXIS Numero,E.PRECEDIC Precio,X.EXISACTUBODEEXIS Bodega,
            X.EXISACTUDEVOEXIS Devoluciones,(X.EXISACTUBODEEXIS+X.EXISACTUDEVOEXIS) Total
            FROM EXISTENCIAS X JOIN REVISTAS R ON R.CLAVREVI=X.CLAVREVIEXIS
            LEFT JOIN PROVEEDORES P ON P.CLAVPROV=R.CLAVPROVREVI
            JOIN EDICIONES E ON E.CLAVEDIC=X.CLAVEDICEXIS AND E.CLAVREVIEDIC=X.CLAVREVIEXIS
            WHERE 1=1""", "X.CLAVREVIEXIS", "R.TITUREVI,X.NUMEEDICEXIS DESC", "", False),
        "transfers": ("""SELECT A.FOLIAJUS Folio,substr(A.FECHAJUS,1,10) Fecha,A.ORIGAJUS Origen,
            A.DESTAJUS Destino,T.CONCTIPO Concepto,A.OBSERVACION Observaciones,
            COALESCE(SUM(D.CANTDETAAJUS),0) Revistas,A.STATAJUS Estado
            FROM AJUSTES A JOIN TIPOMOVI T ON T.CLAVTIPO=A.TIPOMOVIAJUS
            LEFT JOIN DETAAJUS D ON D.FOLIAJUSDETAAJUS=A.FOLIAJUS
            WHERE substr(A.FECHAJUS,1,10) BETWEEN ? AND ?""", "A.FOLIAJUS", "A.FECHAJUS DESC", " GROUP BY A.FOLIAJUS"),
    }
    if slug not in reports:
        return jsonify({"error": "Reporte desconocido"}), 404
    specification = reports[slug]
    sql, code_column, ordering = specification[:3]
    group = specification[3] if len(specification) > 3 else ""
    uses_dates = specification[4] if len(specification) > 4 else True
    params = [start, end] if uses_dates else []
    search_expressions = {
        "purchases": "(CAST(F.FOLIINTEFACTCOMP AS TEXT) LIKE ? OR CAST(F.FOLIFACTCOMP AS TEXT) LIKE ? OR F.CLAVPROVFACTCOMP LIKE ? OR P.NOMBPROV LIKE ?)",
        "sales": "(CAST(F.FOLIFACTVENT AS TEXT) LIKE ? OR F.CLAVCLIEFACTVENT LIKE ? OR C.NOMBCLIE LIKE ?)",
        "customer-returns": "(CAST(D.FOLIDEVOCLIE AS TEXT) LIKE ? OR D.CLAVCLIEDEVOCLIE LIKE ? OR C.NOMBCLIE LIKE ?)",
        "supplier-returns": "(CAST(D.FOLIDEVOPROV AS TEXT) LIKE ? OR CAST(D.FOLICOMPDEVOPROV AS TEXT) LIKE ? OR D.CLAVPROVDEVOPROV LIKE ? OR P.NOMBPROV LIKE ?)",
        "receivables": "(CAST(X.NOCUENCOBR AS TEXT) LIKE ? OR X.CLAVCLIECUENCOBR LIKE ? OR C.NOMBCLIE LIKE ? OR X.DOCUCUENCOBR LIKE ? OR X.REFECUENCOBR LIKE ?)",
        "payables": "(CAST(X.FOLICUENPORPAGA AS TEXT) LIKE ? OR X.CLAVPROVCUENPORPAGA LIKE ? OR P.NOMBPROV LIKE ? OR X.NUMEDOCUCUENPORPAGA LIKE ? OR T.NOMBCUEN LIKE ?)",
        "cash": "(CAST(R.NOPARTCAJAREGI AS TEXT) LIKE ? OR R.CLAVCLIECAJAREGI LIKE ? OR C.NOMBCLIE LIKE ? OR R.OBSEVALECAJAREGI LIKE ?)",
        "orders": "(CAST(P.FOLIPEDI AS TEXT) LIKE ? OR P.CLAVCLIEPEDI LIKE ? OR C.NOMBCLIE LIKE ? OR CAST(P.FOLICOMPPEDI AS TEXT) LIKE ?)",
        "distribution": "(P.CLAVCLIEPAQU LIKE ? OR C.NOMBCLIE LIKE ? OR C.RUTACLIE LIKE ? OR P.CLAVREVIPAQU LIKE ? OR R.TITUREVI LIKE ?)",
        "inventory": "(X.CLAVREVIEXIS LIKE ? OR R.TITUREVI LIKE ? OR P.NOMBPROV LIKE ? OR X.CLAVEDICEXIS LIKE ? OR CAST(X.NUMEEDICEXIS AS TEXT) LIKE ?)",
        "transfers": "(CAST(A.FOLIAJUS AS TEXT) LIKE ? OR A.ORIGAJUS LIKE ? OR A.DESTAJUS LIKE ? OR A.OBSERVACION LIKE ?)",
    }
    if code:
        expression = search_expressions[slug]
        sql += f" AND {expression}"
        params.extend([f"%{code}%"] * expression.count("?"))
    sql += group + f" ORDER BY {ordering} LIMIT ?"
    params.append(limit)
    current_columns = {
        "purchases": ["Folio", "Factura", "Fecha", "Clave", "Proveedor", "Exento", "Gravado", "IVA", "Total", "Estado"],
        "sales": ["Folio", "Fecha", "Clave", "Cliente", "Tipo", "Exento", "Gravado", "IVA", "Total", "Estado"],
        "customer-returns": ["Folio", "Fecha", "Clave", "Cliente", "Tipo", "Total", "Estado"],
        "supplier-returns": ["Folio", "Referencia", "Fecha", "Clave", "Proveedor", "Total", "Estado"],
        "receivables": ["Movimiento", "Fecha", "Clave", "Cliente", "Concepto", "Documento", "Cargo", "Abono", "Referencia"],
        "payables": ["Movimiento", "Fecha", "Clave", "Proveedor", "Concepto", "Documento", "Importe", "Saldo"],
        "cash": ["Movimiento", "Fecha", "Clave", "Cliente", "Cobrado", "Efectivo", "Cambio", "Retiro", "Observaciones"],
        "orders": ["Folio", "Fecha", "Clave", "Cliente", "Compra", "Estado", "Revistas"],
        "distribution": ["Clave", "Cliente", "Ruta", "Revista", "Titulo", "Cantidad", "Fecha"],
        "transfers": ["Folio", "Fecha", "Origen", "Destino", "Concepto", "Observaciones", "Revistas", "Estado"],
    }
    result = []
    columns = current_columns[slug]
    if find_legacy_database() is not None:
        with legacy_connection() as db:
            cursor = db.execute(sql, params)
            result = [dict(row) for row in cursor.fetchall()]
            columns = [item[0] for item in cursor.description]
    with connection() as current:
        if slug in {"purchases", "sales"}:
            kind = "COMPRA" if slug == "purchases" else "VENTA"
            current_rows = current.execute("""SELECT d.folio,d.document_date,d.party_code,d.party_name,d.sale_type,
                d.subtotal,d.tax,d.total,d.status,
                EXISTS(SELECT 1 FROM item_cancellations c WHERE c.document_id=d.id) has_cancellations
                FROM documents d WHERE d.kind=? AND d.document_date BETWEEN ? AND ?
                ORDER BY d.document_date DESC,d.id DESC""", (kind, start, end)).fetchall()
            for row in current_rows:
                state = "CANCELADA" if row["status"] == 2 else ("PARCIAL" if row["has_cancellations"] else "ACTIVA")
                common = {"Folio": row["folio"], "Fecha": row["document_date"], "Clave": row["party_code"],
                          "Exento": row["subtotal"] if not row["tax"] else 0, "Gravado": row["subtotal"] if row["tax"] else 0,
                          "IVA": row["tax"], "Total": row["total"], "Estado": state}
                if slug == "purchases": common.update(Factura="", Proveedor=row["party_name"])
                else: common.update(Cliente=row["party_name"], Tipo=row["sale_type"])
                result.append(common)
        elif slug == "customer-returns":
            result.extend(dict(row) for row in current.execute("""SELECT folio Folio,document_date Fecha,
                party_code Clave,party_name Cliente,return_category Tipo,total Total,
                CASE status WHEN 1 THEN 'ACTIVA' ELSE 'CANCELADA' END Estado
                FROM documents WHERE kind IN ('DEVOLUCION DE CLIENTE','DEVOLUCION EXTEMPORANEA')
                AND document_date BETWEEN ? AND ?""", (start, end)).fetchall())
        elif slug == "supplier-returns":
            result.extend(dict(row) for row in current.execute("""SELECT folio Folio,'' Referencia,
                document_date Fecha,party_code Clave,party_name Proveedor,total Total,
                CASE status WHEN 1 THEN 'ACTIVA' ELSE 'CANCELADA' END Estado
                FROM documents WHERE kind='DEVOLUCION A PROVEEDOR'
                AND document_date BETWEEN ? AND ?""", (start, end)).fetchall())
        elif slug == "receivables":
            result.extend(dict(row) for row in current.execute("""SELECT a.id Movimiento,a.entry_date Fecha,
                c.code Clave,c.name Cliente,COALESCE(t.name,'') Concepto,a.reference Documento,
                a.charge Cargo,a.payment Abono,a.reference Referencia
                FROM accounts_receivable a JOIN customers c ON c.id=a.customer_id
                LEFT JOIN account_types t ON t.id=a.account_type
                WHERE a.status=1 AND a.entry_date BETWEEN ? AND ?""", (start, end)).fetchall())
        elif slug == "payables":
            result.extend(dict(row) for row in current.execute("""SELECT a.id Movimiento,a.entry_date Fecha,
                s.code Clave,s.name Proveedor,COALESCE(t.name,'') Concepto,a.reference Documento,
                a.amount Importe,a.balance Saldo
                FROM accounts_payable a JOIN suppliers s ON s.id=a.supplier_id
                LEFT JOIN account_types t ON t.id=a.account_type
                WHERE a.status=1 AND a.entry_date BETWEEN ? AND ?""", (start, end)).fetchall())
        elif slug == "cash":
            result.extend(dict(row) for row in current.execute("""SELECT r.id Movimiento,r.entry_date Fecha,
                COALESCE(c.code,'') Clave,COALESCE(c.name,'') Cliente,r.charged Cobrado,
                r.cash Efectivo,r.change_amount Cambio,r.withdrawal Retiro,r.notes Observaciones
                FROM cash_register r LEFT JOIN customers c ON c.id=r.customer_id
                WHERE r.status=1 AND r.entry_date BETWEEN ? AND ?""", (start, end)).fetchall())
        elif slug == "transfers":
            result.extend(dict(row) for row in current.execute("""SELECT d.folio Folio,d.document_date Fecha,
                d.source_store Origen,d.destination_store Destino,'TRASPASO' Concepto,d.notes Observaciones,
                SUM(i.quantity) Revistas,CASE d.status WHEN 1 THEN 'ACTIVO' ELSE 'CANCELADO' END Estado
                FROM documents d JOIN document_items i ON i.document_id=d.id WHERE d.kind='TRASPASO'
                AND d.document_date BETWEEN ? AND ? GROUP BY d.id""", (start, end)).fetchall())
        elif slug == "orders":
            result.extend(dict(row) for row in current.execute("""SELECT o.id Folio,o.order_date Fecha,c.code Clave,
                c.name Cliente,o.purchase_id Compra,o.status Estado,COALESCE(SUM(i.quantity),0) Revistas
                FROM orders o JOIN customers c ON c.id=o.customer_id LEFT JOIN order_items i ON i.order_id=o.id
                WHERE o.order_date BETWEEN ? AND ? GROUP BY o.id""", (start, end)).fetchall())
        elif slug == "distribution":
            result.extend(dict(row) for row in current.execute("""SELECT c.code Clave,c.name Cliente,
                COALESCE(r.name,'') Ruta,p.code Revista,p.title Titulo,k.quantity Cantidad,k.distribution_date Fecha
                FROM packages k JOIN customers c ON c.id=k.customer_id JOIN publications p ON p.id=k.publication_id
                LEFT JOIN routes r ON r.id=c.route_id WHERE k.active=1""").fetchall())
    result.sort(key=lambda row: str(row.get("Fecha", "")), reverse=True)
    if code:
        needle = code.casefold()
        result = [row for row in result if any(needle in str(value or "").casefold() for value in row.values())]
    result = result[:limit]
    numeric_columns = {"Exento", "Gravado", "IVA", "Total", "Cargo", "Abono", "Saldo", "Importe", "Precio", "Cobrado", "Efectivo", "Cambio", "Retiro"}
    totals = {column: round(sum(number(row.get(column)) for row in result), 2) for column in columns if column in numeric_columns}
    return jsonify({"columns": columns, "rows": result, "totals": totals, "count": len(result),
                    "historial_disponible": find_legacy_database() is not None})


if __name__ == "__main__":
    initialize_database()
    threading.Timer(1.0, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(host="127.0.0.1", port=5000, debug=False)
