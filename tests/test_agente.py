"""Pruebas del paquete agente/ (fase 2 del plan del agente IA): saneamiento de la tarjeta, campos de ficha_unidad,
validación de las escrituras, memoria, ficha y adaptadores de modelos con HTTP simulado. Nada sale a la red.

Los nombres, teléfonos, correos y direcciones de estas tarjetas son inventados.
"""
import copy
import json
import os
import re
import unittest
from unittest import mock

import requests

from agente import cobertura, escritura, ficha, herramientas, lectura, memoria, modelos, tarjeta
from agente.datos import CONFIRMADO, POR_CONFIRMAR, SIN_DATO

REF = "C2-AAAA00000001"        # entrega inmediata, de campaña
REF_FUTURA = "C2-BBBB00000002"  # en construcción
REF_OTRA = "C2-CCCC00000003"    # entrega inmediata, otro distrito

# Lo interno de las tarjetas de prueba: nada de esto puede salir de agente/.
INTERNO = ["Persona Ficticia", "Rosa Inventada", "999 888 777", "+51 900 000 000", "ventas@ejemplo.test",
           "270,000", "381,200", "Negociable", "negociable", "Comisión", "3%", "Constructora Ficticia", "Portero",
           "Documentos en regla", "Tiene hipoteca", "se levanta al vender", "Banco Ficticio", "clave 1234",
           "Precio al cierre"]

TARJETA = """# _INFORMACIÓN DEL INMUEBLE_
🔴**TITULARES**
- Persona Ficticia y Rosa Inventada
🔴**NÚMERO DE CONTACTO DE VISITAS.**
- Portero Sr. Ficticio 999 888 777, clave 1234
🔴**COMENTARIOS:**
- Precio al cierre: S/ 270,000. Negociable. Comisión 3%.
🔍DATOS DEL EDIFICIO:

🏢Antigüedad de 9 años.
🏢 Edificio de 8 pisos con ascensor
📍 **Dirección:** Jr. Ficticio 123, Urb. Prueba, Chorrillos, Lima
📍UBICACIÓN:  [https://maps.app.goo.gl/prueba123](https://maps.app.goo.gl/prueba123 "smartCard-inline")
👀CERCA A:
🛣️Av. Principal de Prueba, Av. Secundaria
🌇 Colegio de Prueba, Centro comercial, bancos y mercados
📞 Informes al +51 900 000 000 o ventas@ejemplo.test

🎯DESCRIPCIÓN
🚨 Área total  72.90 mt² .
🌇 Piso 4 con balcón, vista interna
Precio: S/ 285,000 (Negociable)
🛏️03 habitaciones
🧺 Lavandería
🍳 Cocina cerrada con muebles
🌅 Buena iluminación natural
🛏️ Dormitorio principal con baño propio
💧 Mantenimiento 190 soles aprox incluyendo agua.
🎯 ÁREAS COMUNES:
👮 Vigilancia 24/7 para tu seguridad
🌳 Áreas verdes y juegos para niños
🟣 Puede usar su fondo de AFP y el Bono Mi Vivienda.
📃 Documentos en regla y listo para mudarse.
⚖️ Tiene hipoteca con Banco Ficticio que se levanta al vender.
🔴**OBSERVACIONES INTERNAS**
- La dueña prefiere visitas los sábados.
"""

ANUNCIO = ("Depa remodelado de 3 dormitorios en Chorrillos.\nPrecio: S/ 999,000.\nPiso 4, 72.90 m².\n"
           "Sala comedor con balcón.\nMantenimiento aprox. S/ 190.\nApto para Bono MiVivienda y fondo AFP.\n"
           "Documentos en regla.")
PRECISIONES = "No viene amoblado.\nNo tiene estacionamiento."


def unidad(ref, distrito, precio, area, descripcion, entrega, estacionamiento=0, dormitorios=3, fotos=8):
    public = {"public_reference": ref, "operation": "compra", "property_type": "departamento", "district": distrito,
              "zone": None, "public_location_reference": None, "price_amount": precio, "currency": "PEN",
              "bedrooms": dormitorios, "bathrooms": 2, "area_m2": area, "area_total_m2": area, "area_built_m2": area,
              "terrace_area_m2": None, "provenance": "own", "parking_spaces": estacionamiento, "features": [],
              "public_description": descripcion, "availability_confirmed_at": "2026-12-01",
              "media": [{"media_type": "photo", "media_url": f"https://fotos.test/{ref}/{i}.jpg"} for i in range(fotos)]}
    return {"property": {"property_id": "id-" + ref}, "public": public, "delivery": entrega}


class Inventario:
    """El contrato de app.InventoryStore que usa agente/, en memoria."""

    def __init__(self):
        self.unidades = {
            REF: unidad(REF, "Chorrillos", 285000, 72.9, "Proyecto Prueba; unidad 407. Piso 4. Vista INTERNA. "
                        "Entrega según fuente: Entregado.", "inmediata"),
            REF_FUTURA: unidad(REF_FUTURA, "Pueblo Libre", 289460, 56.4, "Proyecto Torre Prueba; unidad 502. Piso 5. "
                               "Entrega según fuente: Dic-27.", "futura", estacionamiento=None, dormitorios=2),
            REF_OTRA: unidad(REF_OTRA, "Surco", 420000, 84.0, "Proyecto Otro; unidad 305. Piso 3.", "inmediata",
                             estacionamiento=2),
        }
        self.tarjetas = {REF: {"card_desc": TARJETA, "client_notice": ""}}
        self.anuncios = {REF: [PRECISIONES, ANUNCIO]}
        self.campanas = [REF]
        self.lecturas = 0

    def unit_item(self, reference):
        self.lecturas += 1
        return copy.deepcopy(self.unidades.get(reference))

    def card_row(self, reference):
        return dict(self.tarjetas.get(reference, {}))

    def ad_facts(self, reference):
        return list(self.anuncios.get(reference, []))

    def active_campaign_references(self):
        return list(self.campanas)

    def photos_for_reference(self, reference, limit=5):
        item = self.unidades.get(reference)
        return [m["media_url"] for m in item["public"]["media"]][:limit] if item else []


def volcado(objeto):
    return json.dumps(objeto, ensure_ascii=False)


# =============================================================================== tarjeta
class TarjetaTest(unittest.TestCase):
    def test_nada_interno_ni_legal_sale_de_la_tarjeta(self):
        datos = volcado(tarjeta.datos_de_tarjeta(TARJETA))
        for texto in INTERNO + ["sábados", "Mi Vivienda", "AFP", "285,000", "72.90"]:
            with self.subTest(texto=texto):
                self.assertNotIn(texto, datos)

    def test_extrae_los_datos_publicos(self):
        datos = tarjeta.datos_de_tarjeta(TARJETA)
        self.assertEqual(datos["antiguedad"], "9 años")
        self.assertEqual(datos["pisos_edificio"], 8)
        self.assertEqual(datos["ascensor"], "con ascensor")
        self.assertEqual(datos["direccion"], "Jr. Ficticio 123, Urb. Prueba, Chorrillos, Lima")
        self.assertEqual(datos["mapa"], "https://maps.app.goo.gl/prueba123")
        self.assertEqual(datos["cercanias"], ["Av. Principal de Prueba, Av. Secundaria",
                                              "Colegio de Prueba, Centro comercial, bancos y mercados"])
        self.assertEqual(datos["areas_comunes"], ["Vigilancia 24/7 para tu seguridad", "Áreas verdes y juegos para niños"])
        self.assertEqual(datos["caracteristicas"], ["Lavandería", "Cocina cerrada con muebles",
                                                    "Buena iluminación natural", "Dormitorio principal con baño propio"])

    def test_un_campo_de_precio_no_se_come_la_descripcion(self):
        datos = tarjeta.datos_de_tarjeta("🎯DESCRIPCIÓN\nPrecio: S/ 300,000\nCocina abierta\nPago de mantenimiento con agua"
                                         "\nTerma eléctrica")
        self.assertEqual(datos["caracteristicas"], ["Cocina abierta", "Terma eléctrica"])

    def test_sin_encabezado_publico_no_hay_nada(self):
        datos = tarjeta.datos_de_tarjeta("Juan Ficticio 999888777\nPrecio de cierre 250 mil\nBonito depa")
        self.assertEqual(volcado(datos), volcado({"antiguedad": None, "pisos_edificio": None, "ascensor": None,
                                                  "direccion": None, "mapa": None, "cercanias": [], "areas_comunes": [],
                                                  "caracteristicas": []}))

    def test_seccion_desconocida_se_descarta(self):
        datos = tarjeta.datos_de_tarjeta("🎯DESCRIPCIÓN\nCocina abierta\n🔴**ALGO NUEVO**\nTexto sin clasificar")
        self.assertEqual(datos["caracteristicas"], ["Cocina abierta"])

    def test_la_tarjeta_del_banco_de_conversaciones(self):
        from tests import banco_conversaciones as banco
        datos = tarjeta.datos_de_tarjeta(banco.tarjeta(banco.UNIVERSO))
        texto = volcado(datos)
        for interno in ("999888777", "381,200", "Constructora de prueba", "Contacto Interno", "Bono Mi Vivienda",
                        "Separación", "56 m²", "119.66"):
            with self.subTest(interno=interno):
                self.assertNotIn(interno, texto)
        self.assertEqual(datos["pisos_edificio"], 12)
        self.assertEqual(datos["antiguedad"], "de estreno")
        self.assertTrue(datos["areas_comunes"] and datos["cercanias"])


# =============================================================================== lectura
class FichaUnidadTest(unittest.TestCase):
    def setUp(self):
        self.inventario = Inventario()

    def dato(self, campo, ref=REF):
        return lectura.ficha_unidad(self.inventario, ref)[campo]

    def test_cada_dato_con_su_fuente_y_estado(self):
        esperado = {
            "precio": ("S/ 285,000", "inventario"), "area": ("72.9 m²", "inventario"), "piso": ("4", "inventario"),
            "dormitorios": ("3", "inventario"), "banos": ("2", "inventario"), "vista": ("Interna", "inventario"),
            "entrega": ("inmediata", "inventario"), "estacionamiento": ("sin estacionamiento incluido", "inventario"),
            "amoblado": ("no viene amoblado", "anuncio"), "antiguedad": ("9 años", "tarjeta"),
            "pisos_del_edificio": ("8", "tarjeta"), "ascensor": ("con ascensor", "tarjeta"),
            "direccion": ("Jr. Ficticio 123, Urb. Prueba, Chorrillos, Lima", "tarjeta"),
            "mapa": ("https://maps.app.goo.gl/prueba123", "tarjeta"),
            "mantenimiento": ("Mantenimiento aprox. S/ 190", "anuncio"),
            "apto_bono_afp": ("Apto para Bono MiVivienda y fondo AFP", "anuncio"),
            "proyecto": ("Prueba", "inventario"), "distrito": ("Chorrillos", "inventario"),
            "fotos_aprobadas": (8, "inventario"),
        }
        datos = lectura.ficha_unidad(self.inventario, REF)
        for campo, (valor, fuente) in esperado.items():
            with self.subTest(campo=campo):
                self.assertEqual(datos[campo], {"valor": valor, "fuente": fuente, "estado": CONFIRMADO})

    def test_nada_interno_ni_el_precio_del_anuncio(self):
        texto = volcado(lectura.ficha_unidad(self.inventario, REF))
        for interno in INTERNO + ["999,000", "Documentos en regla", "sábados"]:
            with self.subTest(interno=interno):
                self.assertNotIn(interno, texto)

    def test_la_situacion_legal_nunca_se_afirma(self):
        datos = lectura.ficha_unidad(self.inventario, REF)
        self.assertEqual(datos["situacion_legal"]["estado"], POR_CONFIRMAR)
        self.assertIn("partida registral", datos["situacion_legal"]["valor"])
        self.assertEqual(datos["aviso"]["estado"], SIN_DATO)
        self.inventario.tarjetas[REF]["client_notice"] = "carga"
        aviso = self.dato("aviso")
        self.assertEqual(aviso["estado"], CONFIRMADO)
        self.assertTrue(aviso["valor"].startswith("⚠️ Importante: este inmueble registra una carga"))

    def test_caracteristicas_de_tarjeta_y_anuncio_sin_cifras_del_anuncio(self):
        textos = [c["texto"] for c in self.dato("caracteristicas")["valor"]]
        self.assertIn("Cocina cerrada con muebles", textos)
        self.assertIn("Sala comedor con balcón", textos)
        self.assertIn("Depa remodelado de 3 dormitorios en Chorrillos", textos)
        self.assertFalse([t for t in textos if re.search(r"S/|m²|precio", t, re.IGNORECASE)])

    def test_unidad_inexistente(self):
        datos = lectura.ficha_unidad(self.inventario, "C2-NOEXISTE0000")
        self.assertFalse(datos["encontrada"])
        self.assertNotIn("precio", datos)

    def test_unidad_en_construccion_sin_tarjeta(self):
        datos = lectura.ficha_unidad(self.inventario, REF_FUTURA)
        self.assertEqual(datos["entrega"]["valor"], "en construcción, entrega Dic 2027")
        self.assertEqual(datos["estacionamiento"], {"valor": None, "fuente": "inventario", "estado": POR_CONFIRMAR})
        for campo in ("antiguedad", "direccion", "mapa", "mantenimiento", "amoblado", "cercanias", "vista"):
            with self.subTest(campo=campo):
                self.assertEqual(datos[campo]["estado"], SIN_DATO)

    def test_estacionamiento_sin_confirmar_si_esta_incluido(self):
        dato = self.dato("estacionamiento", REF_OTRA)
        self.assertEqual(dato["estado"], POR_CONFIRMAR)
        self.assertEqual(dato["valor"], "2 estacionamientos; falta confirmar si está incluido en el precio")

    def test_sin_estacionamiento_en_inventario_pero_si_en_el_anuncio(self):
        self.inventario.unidades[REF]["public"]["parking_spaces"] = None
        self.assertEqual(self.dato("estacionamiento"),
                         {"valor": "sin estacionamiento", "fuente": "anuncio", "estado": CONFIRMADO})


class UnidadDelAnuncioTest(unittest.TestCase):
    def setUp(self):
        self.inventario = Inventario()

    def test_la_unidad_en_foco_manda(self):
        resultado = lectura.unidad_del_anuncio(self.inventario, {"unidad_en_foco": REF_OTRA})
        self.assertEqual(resultado["referencia"], {"valor": REF_OTRA, "fuente": "memoria", "estado": CONFIRMADO})

    def test_una_sola_campana_activa(self):
        resultado = lectura.unidad_del_anuncio(self.inventario, {})
        self.assertEqual(resultado["referencia"], {"valor": REF, "fuente": "campana", "estado": CONFIRMADO})

    def test_varias_campanas_y_el_anuncio_decide(self):
        self.inventario.campanas = [REF, REF_OTRA]
        referido = {"headline": "3D en Chorrillos a S/ 285,000", "body": "3 dormitorios, 72.9 m², entrega inmediata."}
        resultado = lectura.unidad_del_anuncio(self.inventario, {}, referido)
        self.assertEqual(resultado["referencia"], {"valor": REF, "fuente": "anuncio", "estado": CONFIRMADO})

    def test_varias_campanas_sin_pista_pregunta(self):
        self.inventario.campanas = [REF, REF_OTRA]
        resultado = lectura.unidad_del_anuncio(self.inventario, {}, {"headline": "Tu depa ideal", "body": ""})
        self.assertEqual(resultado["referencia"]["estado"], POR_CONFIRMAR)
        self.assertEqual([c["referencia"] for c in resultado["candidatas"]], [REF, REF_OTRA])
        self.assertEqual(resultado["candidatas"][1]["distrito"], "Surco")

    def test_sin_campanas(self):
        self.inventario.campanas = []
        self.assertEqual(lectura.unidad_del_anuncio(self.inventario, {})["referencia"]["estado"], SIN_DATO)


class DatosDelAnuncioTest(unittest.TestCase):
    def test_sin_precio_metraje_ni_legal(self):
        lineas = lectura.datos_del_anuncio(Inventario(), REF)["lineas"]["valor"]
        self.assertIn("Mantenimiento aprox. S/ 190", lineas)
        self.assertIn("No tiene estacionamiento", lineas)
        for fuera in ("Precio: S/ 999,000", "Piso 4, 72.90 m²", "Documentos en regla"):
            with self.subTest(fuera=fuera):
                self.assertNotIn(fuera, lineas)

    def test_sin_anuncio(self):
        self.assertEqual(lectura.datos_del_anuncio(Inventario(), REF_OTRA)["lineas"]["estado"], SIN_DATO)


class RespuestaAprobadaTest(unittest.TestCase):
    def setUp(self):
        self.inventario = Inventario()

    def texto(self, tema, ref=""):
        return lectura.respuesta_aprobada(self.inventario, tema, ref)

    def test_cuota_inicial_con_el_monto_del_inventario(self):
        texto = self.texto("cuota_inicial", REF)["texto"]["valor"]
        self.assertIn("desde el 10% del precio (unos S/ 28,500)", texto)
        self.assertNotIn("(unos", self.texto("cuota_inicial")["texto"]["valor"])

    def test_bono_con_la_linea_del_anuncio(self):
        respuesta = self.texto("bono", REF)
        self.assertEqual(respuesta["texto"]["valor"], lectura.TEXTO_BONO)
        self.assertEqual(respuesta["del_anuncio"]["valor"], "Apto para Bono MiVivienda y fondo AFP")

    def test_legal_avisa_la_carga(self):
        self.assertEqual(self.texto("legal", REF)["texto"]["valor"], lectura.TEXTO_LEGAL)
        self.inventario.tarjetas[REF]["client_notice"] = "carga"
        self.assertEqual(self.texto("legal", REF)["texto"]["valor"], lectura.TEXTO_CARGA)

    def test_visitas_segun_la_entrega(self):
        self.assertEqual(self.texto("visitas", REF)["texto"]["valor"], lectura.VISITA_INMEDIATA)
        self.assertEqual(self.texto("visitas", REF_FUTURA)["texto"]["valor"], lectura.VISITA_FUTURA)
        self.assertEqual(self.texto("visitas")["texto"]["estado"], SIN_DATO)

    def test_negociacion_con_el_precio_publicado(self):
        self.assertEqual(self.texto("negociacion", REF)["texto"]["valor"],
                         "El precio publicado es S/ 285,000. Una oferta distinta la revisa un asesor de "
                         f"{lectura.MARCA}.")

    def test_temas_sin_texto_aprobado_derivan(self):
        for tema in ("proceso_compra", "separacion", "fuera_de_lima"):
            with self.subTest(tema=tema):
                respuesta = self.texto(tema, REF)
                self.assertEqual(respuesta["texto"]["estado"], SIN_DATO)
                self.assertEqual(respuesta["nota"], lectura.PENDIENTE_DE_ARENZ)


class CoberturaTest(unittest.TestCase):
    def test_temas_que_piden_los_clientes(self):
        filas = {tema: estado for tema, estado, _ in cobertura.cobertura(Inventario(), REF)}
        self.assertEqual(len(filas), len(cobertura.TEMAS))
        self.assertEqual([t for t, e in filas.items() if e != CONFIRMADO], ["clósets"])


# =============================================================================== escritura
class EscrituraTest(unittest.TestCase):
    def setUp(self):
        self.inventario = Inventario()
        self.memoria = memoria.nueva()

    def herramienta(self, *mensajes, nombre_valido=None):
        return escritura.Escritura(self.inventario, self.memoria, list(mensajes), nombre_valido=nombre_valido)

    def test_nombre_con_cita_literal_aunque_llegue_tarde(self):
        e = self.herramienta("Hola, quiero info del depa", "ok", "por cierto, soy ana maría", "¿tiene cochera?")
        self.assertEqual(e.guardar_dato_del_lead("nombre", "ana maría", "soy ana maria"),
                         {"ok": True, "campo": "nombre", "guardado": "Ana María"})
        self.assertEqual(self.memoria["lead"]["nombre"]["fuente"], "cliente")
        self.assertEqual(e.acciones[0]["tipo"], "guardar_dato")

    def test_nombres_que_no_se_guardan(self):
        e = self.herramienta("Precio", "Hola soy Ana", "Información por favor", "Lucía 2")
        for valor, cita in (("Precio", "Precio"), ("Pedro", "Hola soy Pedro"), ("Pedro", "Hola soy Ana"),
                            ("Información", "Información por favor"), ("Lucía 2", "Lucía 2"), ("", "Hola soy Ana")):
            with self.subTest(valor=valor, cita=cita):
                self.assertFalse(e.guardar_dato_del_lead("nombre", valor, cita)["ok"])
        self.assertIsNone(self.memoria["lead"]["nombre"])
        self.assertEqual(e.acciones, [])

    def test_nunca_pisa_un_nombre_cargado_por_un_asesor(self):
        self.memoria = memoria.cargar({}, {"full_name": "Carmen Ficticia", "full_name_source": "manual"})
        resultado = self.herramienta("me llamo Carmencita").guardar_dato_del_lead("nombre", "Carmencita", "me llamo Carmencita")
        self.assertEqual(resultado, {"ok": False, "error": "el nombre lo cargó un asesor: no se cambia"})
        self.assertEqual(self.memoria["lead"]["nombre"]["valor"], "Carmen Ficticia")

    def test_validacion_adicional_del_nombre(self):
        e = self.herramienta("soy Ana", nombre_valido=lambda nombre: None)
        self.assertFalse(e.guardar_dato_del_lead("nombre", "Ana", "soy Ana")["ok"])

    def test_normaliza_plazo_pago_credito_y_encaje(self):
        casos = (("plazo", "lo antes posible", "inmediato"), ("plazo", "en 3 meses", "1_3_meses"),
                 ("plazo", "a fin de año", "6_12_meses"), ("plazo", "todavía no sé", "sin_definir"),
                 ("forma_pago", "con crédito hipotecario", "credito_hipotecario"), ("forma_pago", "al contado", "contado"),
                 ("forma_pago", "parte ahorros y parte crédito", "mixto"),
                 ("estado_credito", "ya estoy precalificado", "aprobado"),
                 ("se_adapta", "sí, pero me falta la cochera", "parcial"), ("se_adapta", "sí me gusta", "si"),
                 ("se_adapta", "no, es muy pequeño", "no"))
        for campo, texto, esperado in casos:
            with self.subTest(campo=campo, texto=texto):
                resultado = self.herramienta(texto).guardar_dato_del_lead(campo, texto, texto)
                self.assertEqual(resultado["guardado"], esperado)
                self.assertEqual(self.memoria["lead"][campo]["texto"], texto)

    def test_un_dato_sin_etiqueta_se_guarda_con_su_texto(self):
        resultado = self.herramienta("cuando me paguen la gratificación").guardar_dato_del_lead(
            "plazo", "cuando le paguen la gratificación", "cuando me paguen la gratificación")
        self.assertEqual(resultado["guardado"], "cuando le paguen la gratificación")

    def test_la_cita_tiene_que_ser_del_cliente(self):
        resultado = self.herramienta("¿Tiene cochera?").guardar_dato_del_lead("forma_pago", "contado", "pagaré al contado")
        self.assertFalse(resultado["ok"])
        self.assertIsNone(self.memoria["lead"]["forma_pago"])

    def test_requisitos_y_objeciones_se_acumulan_sin_repetir(self):
        e = self.herramienta("necesito cochera", "necesito cochera sí o sí", "está caro")
        e.guardar_dato_del_lead("requisito", "cochera", "necesito cochera")
        e.guardar_dato_del_lead("requisito", "Cochera", "necesito cochera sí o sí")
        e.guardar_dato_del_lead("objecion", "precio alto", "está caro")
        self.assertEqual([r["texto"] for r in self.memoria["lead"]["requisitos"]], ["cochera"])
        self.assertEqual([r["texto"] for r in self.memoria["lead"]["objeciones"]], ["precio alto"])

    def test_campo_desconocido(self):
        self.assertFalse(self.herramienta("hola").guardar_dato_del_lead("telefono", "999", "hola")["ok"])

    def test_ficha_una_sola_vez(self):
        e = self.herramienta("quiero ver la ficha")
        self.assertTrue(e.enviar_ficha(REF)["ok"])
        self.assertTrue(e.enviar_ficha(REF)["ya_enviada"])
        self.assertFalse(e.enviar_ficha("C2-NOEXISTE0000")["ok"])
        self.assertEqual(e.acciones, [{"tipo": "enviar_ficha", "referencia": REF}])
        self.assertEqual(self.memoria["unidad_en_foco"], REF)

    def test_fotos_aprobadas_sin_repetir_y_hasta_cinco(self):
        e = self.herramienta("más fotos")
        self.assertEqual(e.enviar_fotos(REF, 5), {"ok": True, "enviadas": 5, "quedan": 3})
        self.assertEqual(e.enviar_fotos(REF, 5), {"ok": True, "enviadas": 3, "quedan": 0})
        self.assertFalse(e.enviar_fotos(REF, 1)["ok"])
        enviadas = [u for a in e.acciones for u in a["urls"]]
        self.assertEqual(len(enviadas), len(set(enviadas)))
        self.assertEqual(set(enviadas), set(self.inventario.photos_for_reference(REF, limit=50)))
        for cantidad in (0, 6, True, "3"):
            with self.subTest(cantidad=cantidad):
                self.assertFalse(e.enviar_fotos(REF_OTRA, cantidad)["ok"])

    def test_sin_fotos_aprobadas(self):
        self.inventario.unidades[REF_OTRA]["public"]["media"] = []
        self.assertFalse(self.herramienta("fotos").enviar_fotos(REF_OTRA, 2)["ok"])

    def test_visita_solo_de_entrega_inmediata_y_con_lo_que_dijo_el_cliente(self):
        e = self.herramienta("Sí claro, sería para mañana a las 10")
        self.assertFalse(e.registrar_visita(REF_FUTURA, "mañana a las 10")["ok"])
        self.assertFalse(e.registrar_visita(REF, "el sábado")["ok"])
        resultado = e.registrar_visita(REF, "mañana a las 10")
        self.assertTrue(resultado["ok"])
        # Sin una hora revisada en la agenda no es una visita agendada: es una solicitud que confirma un asesor.
        self.assertEqual(resultado["agenda"], "sin_hora")
        self.assertIn(f"Solicitud de visita registrada para la referencia {REF}", resultado["hecho"])
        self.assertIn("No digas que la visita está registrada", resultado["hecho"])
        self.assertTrue(e.registrar_visita(REF, "mañana a las 10")["ya_registrada"])
        self.assertEqual(e.acciones, [{"tipo": "registrar_visita", "referencia": REF, "preferencia": "mañana a las 10"}])
        self.assertTrue(self.herramienta("sí").registrar_visita(REF_OTRA, escritura.SIN_PREFERENCIA)["ok"])

    def test_derivar_una_vez_por_tipo(self):
        e = self.herramienta("quiero que me llamen")
        self.assertFalse(e.derivar_a_asesor("urgente", "quiere que lo llamen")["ok"])
        self.assertFalse(e.derivar_a_asesor("llamada", "")["ok"])
        self.assertTrue(e.derivar_a_asesor("llamada", "quiere que lo llamen")["ok"])
        self.assertTrue(e.derivar_a_asesor("llamada", "insiste")["ya_derivado"])
        self.assertEqual(len(e.acciones), 1)

    def test_cerrar(self):
        e = self.herramienta("lo voy a pensar")
        self.assertFalse(e.cerrar_conversacion("aburrido")["ok"])
        self.assertTrue(e.cerrar_conversacion("lo_pensara")["ok"])
        self.assertEqual(self.memoria["cerrada"], "lo_pensara")


# =============================================================================== herramientas
class HerramientasTest(unittest.TestCase):
    def setUp(self):
        self.inventario = Inventario()
        self.h = herramientas.Herramientas(self.inventario, memoria.nueva(), ["soy Ana", "lo antes posible"])

    def test_esquemas_estrictos(self):
        for especificacion in herramientas.ESPECIFICACIONES:
            with self.subTest(herramienta=especificacion["nombre"]):
                esquema = especificacion["parametros"]
                self.assertIs(esquema["additionalProperties"], False)
                self.assertEqual(sorted(esquema["required"]), sorted(esquema["properties"]))
                self.assertTrue(especificacion["descripcion"])
        self.assertEqual({e["nombre"] for e in herramientas.ESPECIFICACIONES},
                         {"unidad_del_anuncio", "ficha_unidad", "datos_del_anuncio", "respuesta_aprobada",
                          "guardar_dato_del_lead", "enviar_ficha", "enviar_fotos", "consultar_agenda",
                          "registrar_visita", "agendar_llamada",
                          "derivar_a_asesor", "cerrar_conversacion"})

    def test_argumentos_invalidos_no_se_ejecutan(self):
        casos = (("ficha_unidad", {}), ("ficha_unidad", {"referencia": REF, "extra": 1}),
                 ("ficha_unidad", {"referencia": 5}), ("enviar_fotos", {"referencia": REF, "cantidad": True}),
                 ("respuesta_aprobada", {"tema": "hipotecas", "referencia": ""}), ("enviar_fotos", "{no es json"),
                 ("borrar_todo", {}))
        for nombre, argumentos in casos:
            with self.subTest(nombre=nombre, argumentos=argumentos):
                resultado = self.h.ejecutar(nombre, argumentos)
                self.assertFalse(resultado["ok"])
        self.assertEqual(self.h.acciones, [])
        self.assertEqual(self.inventario.lecturas, 0)

    def test_argumentos_en_json(self):
        resultado = self.h.ejecutar("guardar_dato_del_lead", '{"campo": "nombre", "valor": "Ana", "cita": "soy Ana"}')
        self.assertTrue(resultado["ok"])
        self.assertEqual(self.h.registro[-1]["argumentos"]["valor"], "Ana")

    def test_fuente_caida(self):
        self.inventario.unit_item = mock.Mock(side_effect=requests.ConnectionError("sin red"))
        self.assertEqual(self.h.ejecutar("ficha_unidad", {"referencia": REF}), {"ok": False, "error": "fuente_no_disponible"})
        self.assertTrue(self.h.fallo)

    def test_registro_de_llamadas(self):
        self.h.ejecutar("unidad_del_anuncio", {})
        self.h.ejecutar("ficha_unidad", {"referencia": REF})
        self.assertEqual([r["nombre"] for r in self.h.registro], ["unidad_del_anuncio", "ficha_unidad"])
        self.assertEqual(self.h.registro[1]["resultado"]["precio"]["valor"], "S/ 285,000")


# =============================================================================== memoria
class MemoriaTest(unittest.TestCase):
    def test_se_siembra_con_lo_que_sabia_la_v1(self):
        m = memoria.cargar({"customer_name": "Ana", "campaign": {"ref": REF, "step": "timeline"}})
        self.assertEqual(m["lead"]["nombre"]["valor"], "Ana")
        self.assertEqual(m["lead"]["nombre"]["fuente"], "v1")
        self.assertEqual((m["campana"], m["unidad_en_foco"]), (REF, REF))

    def test_la_memoria_guardada_se_completa(self):
        guardada = memoria.nueva()
        guardada["lead"]["plazo"] = {"valor": "inmediato"}
        del guardada["visitas"]
        guardada["desconocida"] = 1
        guardada["fotos_enviadas"] = "no es un dict"
        m = memoria.cargar({"agente": guardada, "customer_name": "Otro"})
        self.assertEqual(m["lead"]["plazo"], {"valor": "inmediato"})
        self.assertEqual(m["visitas"], [])
        self.assertEqual(m["fotos_enviadas"], {})
        self.assertNotIn("desconocida", m)
        self.assertIsNone(m["lead"]["nombre"])  # la memoria del agente manda sobre customer_name

    def test_otra_version_empieza_de_nuevo(self):
        self.assertEqual(memoria.cargar({"agente": {"version": 99, "turnos": 7}})["turnos"], 0)

    def test_el_nombre_manual_manda(self):
        guardada = memoria.nueva()
        guardada["lead"]["nombre"] = {"valor": "Anita", "fuente": "cliente"}
        m = memoria.cargar({"agente": guardada}, {"full_name": "Ana Ficticia", "full_name_source": "manual"})
        self.assertEqual(m["lead"]["nombre"]["valor"], "Ana Ficticia")
        m = memoria.cargar({"agente": guardada}, {"full_name": "Perfil", "full_name_source": "whatsapp_profile"})
        self.assertEqual(m["lead"]["nombre"]["valor"], "Anita")

    def test_historial(self):
        filas = [{"direction": "inbound", "content": f"c{i}"} if i % 2 == 0 else
                 {"direction": "outbound", "content": f"b{i}"} for i in range(20)]
        filas.append({"direction": "inbound", "content": "  "})
        turnos = memoria.historial(filas)
        self.assertEqual(len(turnos), 12)
        self.assertEqual(turnos[-1], {"rol": "bot", "texto": "b19"})
        self.assertEqual(turnos[0], {"rol": "cliente", "texto": "c8"})

    def test_historial_un_adjunto_es_un_aviso_con_su_antiguedad(self):
        ahora = "2026-12-12T22:15:52+00:00"
        filas = [{"direction": "outbound", "content": "¿Quieres más fotos?", "created_at": "2026-11-28T21:39:42+00:00"},
                 {"direction": "inbound", "content": "[El cliente envió un audio]", "created_at": "2026-12-01T00:22:55Z"},
                 {"direction": "outbound", "content": "[El cliente envió una imagen]", "created_at": "2026-12-01T00:22:57Z"},
                 {"direction": "inbound", "content": "ya te lo escribo", "created_at": "2026-12-12T20:00:00+00:00"}]
        turnos = memoria.historial(filas, ahora=ahora)
        self.assertEqual(turnos[1], {"rol": "cliente", "aviso": True, "texto":
                                     "[Aviso del sistema: el cliente envió un audio hace 11 días. No es parte de su "
                                     "mensaje de ahora, que es de texto.]"})
        # Solo lo que envió el cliente es un aviso: el bot puede citar esa frase.
        self.assertEqual(turnos[2], {"rol": "bot", "texto": "[El cliente envió una imagen]"})
        self.assertEqual(turnos[3], {"rol": "cliente", "texto": "ya te lo escribo"})
        # Sin fecha (un historial antiguo): sigue siendo un aviso, sin antigüedad.
        sin_fecha = memoria.historial([{"direction": "inbound", "content": "[El cliente envió un sticker]"}], ahora=ahora)
        self.assertEqual(sin_fecha, [{"rol": "cliente", "aviso": True, "texto":
                                      "[Aviso del sistema: el cliente envió un sticker en un mensaje anterior. No es "
                                      "parte de su mensaje de ahora, que es de texto.]"}])

    def test_historial_un_adjunto_viejo_al_final_no_se_pega_al_mensaje_de_ahora(self):
        """El 12/12 la sombra respondió "no puedo abrir imágenes" a un texto: lo último del historial era una imagen
        del 30/11, sin respuesta."""
        ahora = "2026-12-12T22:15:52+00:00"
        bot = {"direction": "outbound", "content": "¿Me lo escribes, por favor?", "created_at": "2026-12-01T00:22:57Z"}
        imagen = {"direction": "inbound", "content": "[El cliente envió una imagen]"}
        vieja = {**imagen, "created_at": "2026-12-01T00:23:15.192079+00:00"}
        self.assertEqual(memoria.historial([bot, vieja], ahora=ahora),
                         [{"rol": "bot", "texto": "¿Me lo escribes, por favor?"}])
        self.assertEqual(memoria.historial([bot, vieja, vieja], ahora=ahora),
                         [{"rol": "bot", "texto": "¿Me lo escribes, por favor?"}])
        # La que acaba de enviar sí acompaña a su mensaje.
        reciente = memoria.historial([bot, {**imagen, "created_at": "2026-12-12T22:15:20+00:00"}], ahora=ahora)
        self.assertEqual(reciente[-1], {"rol": "cliente", "aviso": True, "texto":
                                        "[Aviso del sistema: el cliente acaba de enviar una imagen, que no se puede "
                                        "abrir ni leer por aquí.]"})
        # Sin fecha no se sabe: se queda, dicha como algo anterior.
        self.assertIn("en un mensaje anterior", memoria.historial([bot, imagen], ahora=ahora)[-1]["texto"])
        # Sin `ahora`, cuenta este instante (AGENTE_IA=campana u on).
        self.assertEqual(len(memoria.historial([bot, vieja])), 1)

    def test_a_estado_v1(self):
        estado = {"recent_turns": [{"direction": "user", "content": str(i)} for i in range(4)], "otro": 1}
        m = memoria.cargar({"campaign": {"ref": REF, "step": "name"}})
        m["lead"]["nombre"] = {"valor": "Ana"}
        nuevo = memoria.a_estado_v1(m, estado, "Lo antes posible", "¿Crédito o contado?")
        self.assertEqual(nuevo["customer_name"], "Ana")
        self.assertEqual(nuevo["campaign"], {"ref": REF, "step": "fit"})
        self.assertEqual(nuevo["recent_turns"][-2:], [{"direction": "user", "content": "Lo antes posible"},
                                                      {"direction": "assistant", "content": "¿Crédito o contado?"}])
        self.assertEqual(len(nuevo["recent_turns"]), 4)
        self.assertEqual((nuevo["otro"], nuevo["agente"]["turnos"]), (1, 1))
        self.assertEqual(len(estado["recent_turns"]), 4)
        self.assertNotIn("agente", estado)

    def test_paso_del_guion_v1(self):
        m = memoria.nueva()
        pasos = []
        for campo in ("nombre", "se_adapta", "plazo", "forma_pago"):
            pasos.append(memoria.paso_v1(m))
            m["lead"][campo] = {"valor": "x"}
        pasos.append(memoria.paso_v1(m))
        m["cerrada"] = "lo_pensara"
        pasos.append(memoria.paso_v1(m))
        self.assertEqual(pasos, ["name", "fit", "timeline", "payment", "after", "done"])


# =============================================================================== ficha
class FichaTest(unittest.TestCase):
    def setUp(self):
        self.inventario = Inventario()

    def test_ficha_escrita_por_el_codigo(self):
        texto = ficha.armar_ficha(lectura.ficha_unidad(self.inventario, REF))
        for linea in ("🏠 DEPARTAMENTO EN VENTA – PRUEBA, CHORRILLOS", "💰 PRECIO DE VENTA: S/ 285,000",
                      "🚗 Sin estacionamiento incluido", "📐 Área: 72.9 m²", "🏢 Piso: 4", "📅 Entrega inmediata",
                      "• Antigüedad: 9 años", "• Jr. Ficticio 123, Urb. Prueba, Chorrillos, Lima",
                      lectura.VISITA_INMEDIATA, f"Ref. {REF}"):
            with self.subTest(linea=linea):
                self.assertIn(linea, texto)
        for interno in INTERNO + ["999,000", "Documentos en regla"]:
            with self.subTest(interno=interno):
                self.assertNotIn(interno, texto)

    def test_toda_cifra_de_la_ficha_esta_en_los_datos(self):
        for ref in (REF, REF_FUTURA, REF_OTRA):
            datos = lectura.ficha_unidad(self.inventario, ref)
            texto = ficha.armar_ficha(datos)
            fuente = volcado(datos)
            for cifra in re.findall(r"\d[\d,.]*\d|\d", texto):
                with self.subTest(ref=ref, cifra=cifra):
                    self.assertIn(cifra, fuente)

    def test_en_construccion_ofrece_brochure(self):
        texto = ficha.armar_ficha(lectura.ficha_unidad(self.inventario, REF_FUTURA))
        self.assertIn("📅 En construcción, entrega Dic 2027", texto)
        self.assertIn("🚗 Estacionamiento: por confirmar", texto)
        self.assertIn(lectura.VISITA_FUTURA, texto)
        self.assertNotIn(lectura.VISITA_INMEDIATA, texto)

    def test_el_aviso_va_al_final(self):
        self.inventario.tarjetas[REF]["client_notice"] = "carga"
        texto = ficha.armar_ficha(lectura.ficha_unidad(self.inventario, REF))
        self.assertTrue(texto.endswith(lectura.TEXTO_CARGA))
        self.assertLess(texto.index(f"Ref. {REF}"), texto.index("⚠️"))

    def test_unidad_inactiva(self):
        self.assertIsNone(ficha.Fichas(self.inventario).ficha("C2-NOEXISTE0000"))

    def test_generada_una_vez_y_de_nuevo_si_cambian_los_datos(self):
        fichas = ficha.Fichas(self.inventario)
        primera = fichas.ficha(REF)
        self.assertEqual(fichas.ficha(REF), primera)
        self.assertEqual(fichas.generadas, 1)
        self.inventario.unidades[REF]["public"]["price_amount"] = 279000
        self.assertIn("S/ 279,000", fichas.ficha(REF))
        self.assertEqual(fichas.generadas, 2)


# =============================================================================== modelos
class HTTPFalso:
    """requests.post simulado: devuelve las respuestas en orden y guarda lo enviado."""

    def __init__(self, *respuestas):
        self.respuestas = list(respuestas)
        self.enviados = []

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.enviados.append({"url": url, "headers": headers, "json": copy.deepcopy(json), "timeout": timeout})
        respuesta = self.respuestas.pop(0)
        if isinstance(respuesta, Exception):
            raise respuesta
        estado, cuerpo, cabeceras = respuesta if len(respuesta) == 3 else (*respuesta, {})
        falsa = mock.Mock(status_code=estado, headers=cabeceras)
        falsa.json.return_value = cuerpo
        return falsa


INSTRUCCIONES = "Eres la asesora de prueba."
SPECS = herramientas.Herramientas.especificaciones()
PENSAMIENTO = {"type": "thinking", "thinking": "", "signature": "firma-opaca"}


def anthropic_con_herramienta():
    return {"model": "claude-haiku-5-5", "stop_reason": "tool_use",
            "content": [PENSAMIENTO, {"type": "text", "text": "Reviso la ficha."},
                        {"type": "tool_use", "id": "toolu_1", "name": "ficha_unidad", "input": {"referencia": REF}}],
            "usage": {"input_tokens": 50, "cache_read_input_tokens": 1200, "cache_creation_input_tokens": 0,
                      "output_tokens": 30}}


def anthropic_final(texto="El precio es S/ 285,000."):
    return {"model": "claude-haiku-5-5", "stop_reason": "end_turn", "content": [{"type": "text", "text": texto}],
            "usage": {"input_tokens": 80, "cache_read_input_tokens": 1250, "cache_creation_input_tokens": 0,
                      "output_tokens": 12}}


class AnthropicTest(unittest.TestCase):
    def adaptador(self, http, modelo="claude-haiku-5-5", **opciones):
        return modelos.Anthropic(modelo, "clave-de-prueba", post=http, dormir=mock.Mock(), **opciones)

    def test_solicitud(self):
        http = HTTPFalso((200, anthropic_final()))
        self.adaptador(http).responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "¿Precio?"}], SPECS)
        enviado = http.enviados[0]
        self.assertEqual(enviado["url"], "https://api.anthropic.com/v1/messages")
        self.assertEqual(enviado["headers"]["x-api-key"], "clave-de-prueba")
        self.assertEqual(enviado["headers"]["anthropic-version"], "2026-10-21")
        self.assertNotIn("anthropic-beta", enviado["headers"])
        cuerpo = enviado["json"]
        self.assertEqual(cuerpo["system"], [{"type": "text", "text": INSTRUCCIONES, "cache_control": {"type": "ephemeral"}}])
        self.assertEqual(cuerpo["cache_control"], {"type": "ephemeral"})
        self.assertEqual(cuerpo["tool_choice"], {"type": "auto"})
        self.assertEqual(cuerpo["output_config"], {"effort": "low"})
        self.assertEqual(cuerpo["messages"], [{"role": "user", "content": "¿Precio?"}])
        herramienta = next(t for t in cuerpo["tools"] if t["name"] == "ficha_unidad")
        self.assertEqual(herramienta, {"name": "ficha_unidad", "description": SPECS[1]["descripcion"],
                                       "input_schema": SPECS[1]["parametros"], "strict": True})
        for prohibido in ("temperature", "top_p", "top_k", "thinking", "fallbacks"):
            self.assertNotIn(prohibido, cuerpo)

    def test_sonnet_con_respaldo_del_servidor(self):
        http = HTTPFalso((200, anthropic_final()))
        self.adaptador(http, "claude-sonnet-5-5").responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "hola"}], SPECS)
        self.assertEqual(http.enviados[0]["headers"]["anthropic-beta"], "server-side-fallback-2026-07-01")
        self.assertEqual(http.enviados[0]["json"]["fallbacks"], "default")

    def test_ronda_con_herramienta_devuelve_el_razonamiento_sin_cambios(self):
        http = HTTPFalso((200, anthropic_con_herramienta()), (200, anthropic_final()))
        adaptador = self.adaptador(http)
        conversacion = [{"rol": "usuario", "texto": "¿Precio?"}]
        primera = adaptador.responder(INSTRUCCIONES, conversacion, SPECS)
        self.assertEqual(primera.fin, "herramientas")
        self.assertEqual(primera.llamadas, [{"id": "toolu_1", "nombre": "ficha_unidad", "argumentos": {"referencia": REF}}])
        self.assertEqual(primera.uso, {"modelo": "claude-haiku-5-5", "entrada": 50, "cache_leida": 1200,
                                       "cache_escrita": 0, "salida": 30})
        conversacion += [primera.turno, {"rol": "herramientas", "resultados": [
            {"id": "toolu_1", "contenido": {"precio": "S/ 285,000"}},
            {"id": "toolu_2", "contenido": {"ok": False, "error": "x"}, "error": True}]}]
        segunda = adaptador.responder(INSTRUCCIONES, conversacion, SPECS)
        self.assertEqual((segunda.fin, segunda.texto), ("fin", "El precio es S/ 285,000."))
        mensajes = http.enviados[1]["json"]["messages"]
        self.assertEqual(mensajes[1], {"role": "assistant", "content": anthropic_con_herramienta()["content"]})
        self.assertEqual(mensajes[2]["content"][0], {"type": "tool_result", "tool_use_id": "toolu_1",
                                                     "content": '{"precio": "S/ 285,000"}'})
        self.assertTrue(mensajes[2]["content"][1]["is_error"])

    def test_turno_de_otro_proveedor_se_reconstruye(self):
        http = HTTPFalso((200, anthropic_final()))
        turno = {"rol": "asistente", "texto": "", "proveedor": "openai", "crudo": [{"type": "function_call"}],
                 "llamadas": [{"id": "call_1", "nombre": "ficha_unidad", "argumentos": {"referencia": REF}}]}
        self.adaptador(http).responder(INSTRUCCIONES, [
            {"rol": "asistente", "texto": "¡Hola! Soy la asesora."}, {"rol": "usuario", "texto": "precio"}, turno,
            {"rol": "herramientas", "resultados": [{"id": "call_1", "contenido": "{}"}]}], SPECS)
        mensajes = http.enviados[0]["json"]["messages"]
        self.assertEqual(mensajes[0], {"role": "user", "content": modelos.INICIO_POR_EL_BOT})
        self.assertEqual(mensajes[1], {"role": "assistant", "content": [{"type": "text", "text": "¡Hola! Soy la asesora."}]})
        self.assertEqual(mensajes[3]["content"], [{"type": "tool_use", "id": "call_1", "name": "ficha_unidad",
                                                   "input": {"referencia": REF}}])

    def test_rechazo_y_salida_cortada_son_errores(self):
        for motivo in ("refusal", "max_tokens"):
            with self.subTest(motivo=motivo):
                http = HTTPFalso((200, {**anthropic_final(), "stop_reason": motivo}))
                with self.assertRaises(modelos.ErrorDelModelo):
                    self.adaptador(http).responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "x"}], SPECS)

    def test_reintenta_una_vez_si_esta_saturado(self):
        http = HTTPFalso((529, {"type": "error", "error": {"type": "overloaded_error", "message": "x"}}, {"retry-after": "30"}),
                         (200, anthropic_final()))
        adaptador = self.adaptador(http)
        self.assertEqual(adaptador.responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "x"}], SPECS).texto,
                         "El precio es S/ 285,000.")
        adaptador.dormir.assert_called_once_with(2.0)

    def test_no_reintenta_un_error_de_la_solicitud(self):
        http = HTTPFalso((400, {"type": "error", "error": {"type": "invalid_request_error", "message": "x"}}))
        with self.assertRaises(modelos.ErrorDelModelo) as error:
            self.adaptador(http).responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "x"}], SPECS)
        self.assertEqual((error.exception.estado, error.exception.reintentable), (400, False))
        self.assertIn("invalid_request_error", str(error.exception))
        self.assertEqual(len(http.enviados), 1)

    def test_sin_conexion_reintenta_y_falla(self):
        http = HTTPFalso(requests.ConnectionError("x"), requests.Timeout("y"))
        with self.assertRaises(modelos.ErrorDelModelo) as error:
            self.adaptador(http).responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "x"}], SPECS)
        self.assertTrue(error.exception.reintentable)
        self.assertEqual(len(http.enviados), 2)

    def test_la_clave_no_aparece_en_los_errores(self):
        http = HTTPFalso((401, {"type": "error", "error": {"type": "authentication_error", "message": "clave-de-prueba"}}))
        with self.assertRaises(modelos.ErrorDelModelo) as error:
            self.adaptador(http).responder(INSTRUCCIONES, [{"rol": "usuario", "texto": "x"}], SPECS)
        self.assertNotIn("clave-de-prueba", str(error.exception))


def openai_con_herramienta():
    return {"model": "gpt-4.1-mini", "status": "completed",
            "output": [{"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "guardar_dato_del_lead",
                        "arguments": '{"campo":"nombre","valor":"Ana","cita":"soy Ana"}'}],
            "usage": {"input_tokens": 900, "input_tokens_details": {"cached_tokens": 600}, "output_tokens": 25}}


def openai_final(texto="Gracias, Ana."):
    return {"model": "gpt-4.1-mini", "status": "completed",
            "output": [{"type": "message", "id": "msg_1", "role": "assistant",
                        "content": [{"type": "output_text", "text": texto}]}],
            "usage": {"input_tokens": 950, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": 8}}


class OpenAITest(unittest.TestCase):
    def adaptador(self, http):
        return modelos.OpenAI("gpt-4.1-mini", "clave-de-prueba", post=http, dormir=mock.Mock())

    def test_ronda_con_herramienta(self):
        http = HTTPFalso((200, openai_con_herramienta()), (200, openai_final()))
        adaptador = self.adaptador(http)
        conversacion = [{"rol": "asistente", "texto": "¿Me indicas tu nombre?"}, {"rol": "usuario", "texto": "soy Ana"}]
        primera = adaptador.responder(INSTRUCCIONES, conversacion, SPECS)
        cuerpo = http.enviados[0]["json"]
        self.assertEqual(http.enviados[0]["headers"]["Authorization"], "Bearer clave-de-prueba")
        self.assertEqual((cuerpo["store"], cuerpo["instructions"], cuerpo["tool_choice"]), (False, INSTRUCCIONES, "auto"))
        self.assertEqual(cuerpo["input"], [{"role": "assistant", "content": "¿Me indicas tu nombre?"},
                                           {"role": "user", "content": "soy Ana"}])
        self.assertEqual(cuerpo["tools"][0], {"type": "function", "name": "unidad_del_anuncio",
                                              "description": SPECS[0]["descripcion"], "parameters": SPECS[0]["parametros"],
                                              "strict": True})
        self.assertEqual(primera.llamadas, [{"id": "call_1", "nombre": "guardar_dato_del_lead",
                                             "argumentos": {"campo": "nombre", "valor": "Ana", "cita": "soy Ana"}}])
        self.assertEqual(primera.uso, {"modelo": "gpt-4.1-mini", "entrada": 300, "cache_leida": 600, "cache_escrita": 0,
                                       "salida": 25})
        conversacion += [primera.turno, {"rol": "herramientas", "resultados": [{"id": "call_1", "contenido": {"ok": True}}]}]
        segunda = adaptador.responder(INSTRUCCIONES, conversacion, SPECS)
        self.assertEqual(segunda.texto, "Gracias, Ana.")
        entrada = http.enviados[1]["json"]["input"]
        self.assertEqual(entrada[2], openai_con_herramienta()["output"][0])
        self.assertEqual(entrada[3], {"type": "function_call_output", "call_id": "call_1", "output": '{"ok": true}'})

    def test_argumentos_mal_formados_llegan_a_la_validacion(self):
        respuesta = openai_con_herramienta()
        respuesta["output"][0]["arguments"] = '{"campo": "nombre"'
        llamada = self.adaptador(HTTPFalso((200, respuesta))).responder(INSTRUCCIONES, [], SPECS).llamadas[0]
        h = herramientas.Herramientas(Inventario(), memoria.nueva(), ["soy Ana"])
        self.assertFalse(h.ejecutar(llamada["nombre"], llamada["argumentos"])["ok"])

    def test_rechazo_e_incompleta_son_errores(self):
        rechazo = openai_final()
        rechazo["output"][0]["content"] = [{"type": "refusal", "refusal": "no"}]
        incompleta = {**openai_final(), "status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}
        for cuerpo in (rechazo, incompleta):
            with self.subTest(cuerpo=cuerpo["status"]):
                with self.assertRaises(modelos.ErrorDelModelo):
                    self.adaptador(HTTPFalso((200, cuerpo))).responder(INSTRUCCIONES, [], SPECS)

    def test_reintenta_un_429(self):
        http = HTTPFalso((429, {"error": {"code": "rate_limit_exceeded"}}), (200, openai_final()))
        adaptador = self.adaptador(http)
        self.assertEqual(adaptador.responder(INSTRUCCIONES, [], SPECS).texto, "Gracias, Ana.")
        adaptador.dormir.assert_called_once_with(0.5)


class ConfiguracionTest(unittest.TestCase):
    def test_sin_claves_no_hay_adaptador(self):
        with mock.patch.dict(os.environ, {"AGENTE_MODELO": "claude-haiku-5-5"}, clear=True):
            self.assertEqual(modelos.desde_entorno(), (None, None))

    def test_principal_y_respaldo(self):
        entorno = {"AGENTE_MODELO": "claude-haiku-5-5", "AGENTE_MODELO_RESPALDO": "gpt-4.1-mini",
                   "ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o"}
        with mock.patch.dict(os.environ, entorno, clear=True):
            principal, respaldo = modelos.desde_entorno()
        self.assertIsInstance(principal, modelos.Anthropic)
        self.assertIsInstance(respaldo, modelos.OpenAI)
        self.assertEqual((principal.modelo, respaldo.modelo), ("claude-haiku-5-5", "gpt-4.1-mini"))

    def test_por_defecto_haiku_con_sonnet_de_respaldo(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a", "OPENAI_API_KEY": "o"}, clear=True):
            principal, respaldo = modelos.desde_entorno()
        self.assertEqual((principal.modelo, respaldo.modelo), ("claude-haiku-5-5", "claude-sonnet-5-5"))
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "a", "AGENTE_MODELO": " ",
                                          "AGENTE_MODELO_RESPALDO": ""}, clear=True):
            principal, respaldo = modelos.desde_entorno()
        self.assertEqual((principal.modelo, respaldo), ("claude-haiku-5-5", None))
        # Sin la clave de Anthropic no hay agente: no se cambia de proveedor sin que ARENZ lo decida.
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "o"}, clear=True):
            self.assertEqual(modelos.desde_entorno(), (None, None))

    def test_costo(self):
        uso = {"modelo": "claude-haiku-5-5", "entrada": 1_000_000, "cache_leida": 1_000_000, "cache_escrita": 0,
               "salida": 1_000_000}
        self.assertAlmostEqual(modelos.costo(uso), 0.61)
        self.assertAlmostEqual(modelos.costo({**uso, "modelo": "claude-opus-5-5"}), 24.20)
        self.assertIsNone(modelos.costo({"modelo": "otro"}))

    def test_costo_con_el_nombre_fechado_que_devuelve_el_proveedor(self):
        # OpenAI responde "model": "gpt-4.1-mini-2025-04-14": sin esto el costo de la sombra y de la evaluación daba 0.
        uso = {"modelo": "gpt-4.1-mini-2025-04-14", "entrada": 1_000_000, "cache_leida": 0, "cache_escrita": 0,
               "salida": 1_000_000}
        self.assertAlmostEqual(modelos.costo(uso), 2.00)
        self.assertAlmostEqual(modelos.costo({**uso, "modelo": "claude-haiku-5-5-20261015"}), 0.60)
        self.assertIsNone(modelos.costo({**uso, "modelo": "gpt-4.1-mini2"}))


class SinAppTest(unittest.TestCase):
    def test_agente_no_importa_app(self):
        """El paquete no depende de app.py (app.py lo importará en la fase 3; al revés sería circular)."""
        carpeta = os.path.join(os.path.dirname(__file__), "..", "agente")
        for nombre in sorted(os.listdir(carpeta)):
            if nombre.endswith(".py"):
                with self.subTest(archivo=nombre), open(os.path.join(carpeta, nombre), encoding="utf-8") as archivo:
                    self.assertNotRegex(archivo.read(), r"^\s*(?:import app\b|from app\b)", )


if __name__ == "__main__":
    unittest.main()
