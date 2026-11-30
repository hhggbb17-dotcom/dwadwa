import sys
import tempfile
import unittest
from pathlib import Path


RAIZ = Path(__file__).resolve().parents[1]
APLICACION = RAIZ / "PublicacionesEspindola"
sys.path.insert(0, str(APLICACION))

import app as aplicacion  # noqa: E402


class PublicacionWebTest(unittest.TestCase):
    def setUp(self):
        self.temporal = tempfile.TemporaryDirectory()
        self.valores_originales = (
            aplicacion.DATA_DIR,
            aplicacion.DB_PATH,
            aplicacion.LEGACY_DB_PATH,
            aplicacion.COMPANY_IMAGE_PATH,
        )
        datos = Path(self.temporal.name)
        aplicacion.DATA_DIR = datos
        aplicacion.DB_PATH = datos / "sadyv.db"
        aplicacion.LEGACY_DB_PATH = datos / "historial_que_no_existe.db"
        aplicacion.COMPANY_IMAGE_PATH = datos / "imagen_empresa"
        aplicacion.initialize_database()
        aplicacion.app.config.update(TESTING=True)
        self.cliente = aplicacion.app.test_client()

    def tearDown(self):
        (
            aplicacion.DATA_DIR,
            aplicacion.DB_PATH,
            aplicacion.LEGACY_DB_PATH,
            aplicacion.COMPANY_IMAGE_PATH,
        ) = self.valores_originales
        self.temporal.cleanup()

    def test_inicio_y_estado_del_servicio(self):
        self.assertEqual(200, self.cliente.get("/").status_code)
        respuesta = self.cliente.get("/api/estado")
        self.assertEqual(200, respuesta.status_code)
        self.assertEqual("disponible", respuesta.get_json()["estado"])
        self.assertFalse(respuesta.get_json()["historial_original"])

    def test_catalogos_funcionan_con_base_nueva(self):
        respuesta = self.cliente.post("/api/suppliers", json={"code": "PROV-1", "name": "Proveedor de prueba"})
        self.assertEqual(200, respuesta.status_code)
        respuesta = self.cliente.post("/api/customers", json={"code": "CLI-1", "name": "Cliente de prueba"})
        self.assertEqual(200, respuesta.status_code)
        self.assertEqual(1, len(self.cliente.get("/api/suppliers?q=prueba").get_json()))
        self.assertEqual(1, len(self.cliente.get("/api/customers?q=prueba").get_json()))

    def test_actualizaciones_de_busqueda_resurtido_y_proveedores(self):
        first = self.cliente.post("/api/suppliers", json={"name": "Proveedor secuencia Alfa ZZZ", "discount": 12.5})
        second = self.cliente.post("/api/suppliers", json={"name": "Proveedor secuencia Beta ZZZ", "discount": 7})
        self.assertEqual(200, first.status_code)
        self.assertEqual(200, second.status_code)
        suppliers = self.cliente.get("/api/suppliers?q=secuencia").get_json()
        codes = sorted(int(row["code"]) for row in suppliers)
        self.assertEqual(codes[0] + 1, codes[1])
        self.assertEqual(12.5, next(row for row in suppliers if "Alfa" in row["name"])["discount"])

        product = self.cliente.post("/api/products", json={
            "code": "BUS-1", "title": "Producto encontrable", "barcode": "750000000001",
            "edition_number": "10", "edition_name": "Noviembre", "price": 50,
            "customer_discount": 8, "supplier_id": first.get_json()["id"], "initial_stock": 4,
        })
        self.assertEqual(200, product.status_code)
        edition_id = product.get_json()["edition_id"]
        found = self.cliente.get("/api/editions?q=encontrable").get_json()
        self.assertEqual(1, len(found))
        self.assertEqual(8, found[0]["customer_discount"])

        resupply = self.cliente.post("/api/products", json={
            "code": "BUS-1", "title": "Producto encontrable", "barcode": "750000000001",
            "edition_number": "10", "price": 50, "customer_discount": 9,
            "supplier_id": second.get_json()["id"], "existing_edition_id": edition_id,
            "initial_stock": 3, "lot_code": "LOTE-SUR",
        })
        self.assertEqual(200, resupply.status_code)
        with aplicacion.connection() as db:
            edition = db.execute("SELECT stock,customer_discount FROM editions WHERE id=?", (edition_id,)).fetchone()
            lots = db.execute("SELECT COUNT(*) total,SUM(received_quantity) copies FROM stock_lots WHERE edition_id=?", (edition_id,)).fetchone()
        self.assertEqual(7, edition["stock"])
        self.assertEqual(9, edition["customer_discount"])
        self.assertEqual(2, lots["total"])
        self.assertEqual(7, lots["copies"])

        pre_report = self.cliente.get(f"/api/pre-return?supplier={second.get_json()['id']}&q=encontrable")
        self.assertEqual(200, pre_report.status_code)
        self.assertEqual(1, pre_report.get_json()["count"])

    def test_busqueda_de_ventas_y_detalle_de_pedido(self):
        with aplicacion.connection() as db:
            customer_id = db.execute("INSERT INTO customers(code,name,active) VALUES('CLI-BUS','Cliente buscable',1)").lastrowid
            publication_id = db.execute("INSERT INTO publications(code,title,active) VALUES('PED-1','Revista pedido',1)").lastrowid
            edition_id = db.execute("INSERT INTO editions(publication_id,number,stock,active) VALUES(?,'5',10,1)", (publication_id,)).lastrowid
            db.execute("INSERT INTO orders(id,customer_id,order_date,status) VALUES(500,?,'2026-11-30',4)", (customer_id,))
            db.execute("INSERT INTO order_items(id,order_id,publication_id,edition_id,quantity) VALUES(501,500,?,?,3)", (publication_id, edition_id))
        sale = self.cliente.post("/api/documents", json={
            "kind": "VENTA", "operation_date": "2026-11-30", "party_code": "CLI-BUS",
            "sale_type": "CONTADO", "items": [{"edition_id": edition_id, "quantity": 1, "price": 20}],
        })
        self.assertEqual(200, sale.status_code)
        matches = self.cliente.get("/api/sales-for-cancellation?q=buscable&start=2026-01-01&end=2026-12-31").get_json()
        self.assertEqual(sale.get_json()["folio"], matches[0]["folio"])
        report = self.cliente.get("/api/reports/sales?code=buscable&start=2026-01-01&end=2026-12-31").get_json()
        self.assertTrue(any(row["Folio"] == sale.get_json()["folio"] for row in report["rows"]))
        detail = self.cliente.get("/api/orders/500/detail").get_json()
        self.assertEqual("Preparado para reparto", detail["order"]["status_name"])
        self.assertEqual("Revista pedido", detail["items"][0]["title"])

    def test_reportes_abren_sin_base_del_sistema_anterior(self):
        reportes = (
            "inventory", "purchases", "sales", "customer-returns",
            "supplier-returns", "receivables", "payables", "cash",
            "orders", "distribution", "transfers",
        )
        for reporte in reportes:
            with self.subTest(reporte=reporte):
                respuesta = self.cliente.get(f"/api/reports/{reporte}")
                self.assertEqual(200, respuesta.status_code)
                self.assertIn("rows", respuesta.get_json())

    def test_cancelar_un_solo_producto_y_una_cantidad_parcial(self):
        with aplicacion.connection() as db:
            customer_id = db.execute(
                "INSERT INTO customers(code,name,active) VALUES('CLI-VENTA','Cliente venta',1)"
            ).lastrowid
            publication_id = db.execute(
                "INSERT INTO publications(code,title,tax,active) VALUES('REV-1','Revista uno',0,1)"
            ).lastrowid
            edition_id = db.execute(
                """INSERT INTO editions(publication_id,number,name,price,stock,active)
                   VALUES(?,'1','Primera',100,10,1)""",
                (publication_id,),
            ).lastrowid

        sale = self.cliente.post("/api/documents", json={
            "kind": "VENTA", "operation_date": "2026-11-09",
            "party_code": "CLI-VENTA", "sale_type": "CREDITO",
            "items": [{"edition_id": edition_id, "quantity": 2, "price": 100, "discount": 0}],
        })
        self.assertEqual(200, sale.status_code)
        sale_data = sale.get_json()

        detail = self.cliente.get(f"/api/sales/{sale_data['folio']}/items").get_json()
        self.assertEqual(2, detail["items"][0]["available_quantity"])
        item_id = detail["items"][0]["id"]

        cancellation = self.cliente.post(f"/api/sales/{sale_data['folio']}/cancel-items", json={
            "reason": "Producto capturado por error",
            "items": [{"item_id": item_id, "quantity": 1}],
        })
        self.assertEqual(200, cancellation.status_code)
        self.assertEqual("PARCIAL", cancellation.get_json()["document_status"])
        self.assertEqual(100, cancellation.get_json()["document_total"])

        with aplicacion.connection() as db:
            edition = db.execute("SELECT stock FROM editions WHERE id=?", (edition_id,)).fetchone()
            customer = db.execute("SELECT balance FROM customers WHERE id=?", (customer_id,)).fetchone()
            document = db.execute("SELECT total,status FROM documents WHERE id=?", (sale_data["id"],)).fetchone()
            item = db.execute("SELECT quantity,cancelled_quantity FROM document_items WHERE id=?", (item_id,)).fetchone()
            audit = db.execute("SELECT quantity,reason FROM item_cancellations WHERE item_id=?", (item_id,)).fetchone()
        self.assertEqual(9, edition["stock"])
        self.assertEqual(100, customer["balance"])
        self.assertEqual(100, document["total"])
        self.assertEqual(1, document["status"])
        self.assertEqual(1, item["cancelled_quantity"])
        self.assertEqual("Producto capturado por error", audit["reason"])

        detail = self.cliente.get(f"/api/sales/{sale_data['folio']}/items").get_json()
        self.assertEqual(1, detail["items"][0]["available_quantity"])
        self.assertEqual(100, detail["items"][0]["available_amount"])
        sales_report = self.cliente.get("/api/reports/sales?start=2026-01-01&end=2026-12-31").get_json()
        current_sale = next(row for row in sales_report["rows"] if row["Folio"] == sale_data["folio"])
        self.assertEqual("PARCIAL", current_sale["Estado"])
        backup = self.cliente.get("/api/respaldo/completo")
        self.assertEqual(200, backup.status_code)
        self.assertEqual("application/zip", backup.mimetype)

        excessive = self.cliente.post(f"/api/sales/{sale_data['folio']}/cancel-items", json={
            "reason": "Intento inválido", "items": [{"item_id": item_id, "quantity": 2}],
        })
        self.assertEqual(400, excessive.status_code)

        final_cancellation = self.cliente.post(f"/api/sales/{sale_data['folio']}/cancel-items", json={
            "reason": "Cancelar la copia restante", "items": [{"item_id": item_id, "quantity": 1}],
        })
        self.assertEqual(200, final_cancellation.status_code)
        self.assertEqual("CANCELADA", final_cancellation.get_json()["document_status"])
        self.assertEqual(0, final_cancellation.get_json()["document_total"])

        with aplicacion.connection() as db:
            edition = db.execute("SELECT stock FROM editions WHERE id=?", (edition_id,)).fetchone()
            customer = db.execute("SELECT balance FROM customers WHERE id=?", (customer_id,)).fetchone()
            document = db.execute("SELECT total,status FROM documents WHERE id=?", (sale_data["id"],)).fetchone()
            item = db.execute("SELECT cancelled_quantity FROM document_items WHERE id=?", (item_id,)).fetchone()
            audit_count = db.execute("SELECT COUNT(*) total FROM item_cancellations WHERE item_id=?", (item_id,)).fetchone()
        self.assertEqual(10, edition["stock"])
        self.assertEqual(0, customer["balance"])
        self.assertEqual(0, document["total"])
        self.assertEqual(2, document["status"])
        self.assertEqual(2, item["cancelled_quantity"])
        self.assertEqual(2, audit_count["total"])


if __name__ == "__main__":
    unittest.main()
