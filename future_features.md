# Funciones futuras

Ideas para extender fintself más allá de leer movimientos y transferir. Cada una
reutiliza las piezas que ya existen: el login de cada banco, `session_factory`
para usar un navegador propio, las capturas de `tutorials/capture_transfer_flow.py`
+ `tutorials/summarize_captures.py` para escribir selectores, y las protecciones
de las transferencias (dry run, verificación del resumen, límite, registro
anti-duplicados, segundo factor y comprobante).

En ARPA, ambas alimentan el objetivo 5 de su `docs/ROADMAP.md`: conocer el monto
facturado de la tarjeta e invertirlo en un depósito a plazo hasta la fecha de pago.

---

## 1. Depósito a plazo (BICE primero)

**Por qué:** el dinero que se usará para pagar la tarjeta (u otra cuenta) queda
quieto en la cuenta corriente hasta la fecha de pago. Un depósito a plazo que
venza justo antes le saca rentabilidad. No es mucho, pero paga el café.

### Qué debería hacer

1. **Simular** (sin tomar nada): para un monto y un plazo, leer la tasa, el
   interés, el monto final y la fecha de vencimiento que ofrece el banco.
2. **Tomar** el depósito, con las mismas protecciones de las transferencias:
   - dry run por defecto: llega a la pantalla final, lee la simulación y se detiene;
   - verifica que el monto, el plazo y la fecha de vencimiento en pantalla coincidan con lo pedido;
   - límite propio (`FINTSELF_DEPOSIT_MAX_AMOUNT`) y bloqueo de duplicados;
   - segundo factor (BICE Pass) siempre por el usuario;
   - imagen del comprobante, como en las transferencias.
3. **Listar** los depósitos vigentes: monto, tasa, fecha de vencimiento y si es
   renovable. Sirve para avisar vencimientos y para no tomar uno duplicado.

### API propuesta

```python
from fintself.deposits import get_depositor
from fintself.core.models import DepositRequest

depositor = get_depositor("cl_bice", session_factory=...)
cotizacion = depositor.quote(user, password, DepositRequest(amount=500_000, days=30))
# cotizacion.rate, .interest, .final_amount, .maturity_date

resultado = depositor.take(user, password, DepositRequest(amount=500_000, days=30),
                           second_factor=..., confirm=None, dry_run=True)
# resultado.status ("dry_run" | "completed"), .receipt_file, .quote

depositos = depositor.list_deposits(user, password)
```

Modelos nuevos: `DepositRequest` (monto en CLP, días o fecha de vencimiento,
renovable o fijo, cuenta de origen opcional), `DepositQuote` y `DepositResult`.
La clase base `DepositCapable` repetiría la estructura de `TransferCapable`
(preparar → leer → verificar → confirmar → enviar → comprobante).

### Cómo construirlo

1. Captura del flujo con `capture_transfer_flow.py --channel chrome`. Recorre
   "Tomar depósitos a plazo" hasta la pantalla con la simulación y **detente
   antes de confirmar**.
2. Resumen con `summarize_captures.py --texto` y ajuste de selectores.
3. Captura de "Mis depósitos" para `list_deposits`.
4. Tests con fixtures construidos desde esas capturas, como `tests/fixtures/cl/bice/`.

### A considerar

- Plazo mínimo y monto mínimo del banco; días hábiles: si el vencimiento cae en
  feriado o fin de semana, el banco puede moverlo. Validar la fecha que muestra
  la pantalla, no la calculada.
- Tasa según plazo y monto: guardar la tasa leída en el resultado.
- Fijo o renovable: por defecto **fijo**, para que el dinero vuelva a la cuenta
  a tiempo para pagar.

---

## 2. Monitorear la facturación de la tarjeta de crédito

**Por qué:** saber apenas se emite el estado de cuenta cuánto se debe pagar y
hasta cuándo, sin entrar al banco.

### Qué debería hacer

Leer el último estado de cuenta (facturado) de cada tarjeta:

- período facturado y fecha de facturación;
- **fecha de pago** (vencimiento);
- monto total facturado en CLP y USD, y monto mínimo.

Hoy `BiceScraper` ya lee los movimientos facturados nacionales e
internacionales (`tests/fixtures/cl/bice/billed_*.html`). Falta leer los
totales y las fechas del encabezado del estado de cuenta.

### API propuesta

```python
scraper = get_scraper("cl_bice")
estados = scraper.card_statements(user, password)
# [CardStatement(card_id="1234", period_end=date, due_date=date,
#                total_clp=Decimal, total_usd=Decimal, minimum_clp=Decimal), ...]
```

### Detectar un estado de cuenta nuevo (en ARPA)

Una tarea diaria en ARPA llama `card_statements`, compara con el último estado
guardado en `STORAGE_DIR/` (por tarjeta y fecha de facturación) y, si hay uno
nuevo, avisa por Telegram con el total y la fecha de pago. fintself solo lee; la
memoria de "qué ya avisé" vive en ARPA.

---

## 3. Flujo combinado: facturación → depósito a plazo (objetivo 5 de ARPA)

1. ARPA detecta un estado de cuenta nuevo (función 2).
2. Calcula el plazo: días hasta la fecha de pago menos un margen de seguridad
   (por ejemplo, 2 días hábiles), respetando el plazo mínimo del banco.
3. Simula el depósito por el total facturado (función 1, `quote`) y avisa:
   "Facturaste $X, pagas el DD/MM. Depósito a N días: ganas $Y. ¿Lo tomo?"
4. Con "Confirmar" en Telegram (o automático, según configuración), lo toma;
   la aprobación en BICE Pass sigue siendo del usuario.
5. Al vencer el depósito, recuerda pagar la tarjeta (o, más adelante, la paga).

Requisitos: que haya saldo disponible suficiente (leerlo antes de simular) y
que el depósito venza **antes** de la fecha de pago, nunca después.

---

## Pendientes técnicos detectados en el camino

- **Número de comprobante y PDF de BICE:** hoy se guarda una imagen de la
  pantalla de éxito, pero no se lee el número de operación ni se usa un posible
  botón de descarga. Requiere la captura `transfer_05_success`.
- **Transferencias en otros bancos:** Santander y Banco de Chile ya tienen
  login; faltan sus flujos de transferencia, con el mismo método de capturas.
- **`exc_info=True` con loguru:** no imprime el traceback y puede lanzar
  `KeyError` si el mensaje trae llaves. Usar `logger.opt(exception=True)` y
  poner `diagnose=False` para no exponer variables (claves) en los logs.
- **`parse_chilean_amount` devuelve 0 en silencio** ante montos que no puede
  leer (`'1.234,56-'`, `'(1.000)'`, `'12.50'`). Debería lanzar un error.
- **CI de tests:** el único workflow publica en PyPI sin correr `pytest` ni
  `ruff` antes.
