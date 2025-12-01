import os
import random
import time
from threading import Thread, Event
from utils import logger, ParkingManager
from procesado_imaxe import extract_plate, detect_orientation

# -------------------------------------------------------------------
# Constantes y rutas de imágenes
# -------------------------------------------------------------------

# Directorio base del script actual
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Carpeta donde están las imágenes de los coches
IMG_DIR = os.path.join(BASE_DIR, 'Imaxes_coches')

# Lista de rutas a imágenes cuyos nombres contienen "frontal" (solo vistas frontales)
# Esta lista se usa para elegir aleatoriamente una foto de coche a procesar al entrar
FRONTAL_IMAGES = [
    os.path.join(IMG_DIR, f)
    for f in os.listdir(IMG_DIR)
    if os.path.isfile(os.path.join(IMG_DIR, f)) and 'frontal' in f.lower()
]

# -------------------------------------------------------------------
# Definición del sensor/estado global
# -------------------------------------------------------------------

class Sensors:
    """
    Clase estática que actúa como contenedor de flags y datos compartidos entre
    el GraFCET (control de estados) y la interfaz. Se almacenan aquí:
     - Señales de petición (entrada/retirada)
     - Resultado de OCR (placa, orientación)
     - Índices de plaza asignada o a liberar
     - Ruta de la imagen que se está procesando (current_image)
     - Último mensaje de estado para mostrar en UI (last_message)
     - Un diccionario para recordar qué imagen corresponde a cada plaza ocupada
    """

    start_requested     = False   # True si se pulsó "Introducir Vehículo"
    placa_leida         = False   # True si el OCR devolvió una matrícula válida
    plate               = None    # Cadena con la matrícula reconocida
    orientation         = None    # "frontal" o "torcido" (lado de la placa)
    plaza_asignada      = None    # Índice de la plaza asignada (0..n-1)
    movimiento_ok       = False   # True cuando la animación/plataforma ha terminado
    retirada_solicitada = False   # True si se pulsó "Retirar Vehículo"
    retira_plate        = None    # Matrícula del coche a retirar
    retira_plaza_idx    = None    # Índice de la plaza a liberar
    current_image       = None    # Ruta a la imagen que se está procesando en este ciclo
    last_message        = ""      # Mensaje de estado: "ADMITIDO"/"RECHAZADO"/"DUPLICADO"/"RETIRADO"
    plaza_image_map     = {}      # { idx: ruta_imagen }

# Instancia global de sensores
s = Sensors()

# ParkingManager gestiona el estado interno del parking (plazas libres/ocupadas)
parking = ParkingManager()  # Inicializa todas las celdas como {'free': True, 'plate': None}

# -------------------------------------------------------------------
# GraFCET primitives: Step, Transition y motor
# -------------------------------------------------------------------

class Step:
    """
    Representa un paso del GraFCET.
    Cada paso tiene:
     - un nombre (por ejemplo, "EsperarVehiculo")
     - una acción (callable) que se ejecuta periódicamente mientras el paso está activo
    """
    def __init__(self, name, action=None):
        self.name   = name          # Nombre del paso
        self.action = action or (lambda: None)  # Función a ejecutar (o lambda vacío)

class Transition:
    """
    Representa una transición entre dos pasos del GraFCET.
    Contiene:
     - source: el paso origen
     - target: el paso destino
     - condition: función que evalúa si se cumple para disparar la transición
    """
    def __init__(self, source: Step, target: Step, condition):
        self.source    = source      # Paso de partida
        self.target    = target      # Paso destino
        self.condition = condition   # Función booleana que decide cuándo transitar

class GrafcetEngine:
    """
    Motor que ejecuta el GraFCET en un hilo de fondo.
    - Mantiene un conjunto de pasos activos (active_steps).
    - En cada iteración:
        1) Llama a action() de cada paso activo.
        2) Recorre todas las transiciones; si la condición es verdadera y
           el paso fuente está activo, se desactiva fuente y se activa destino.
    """
    def __init__(self, steps: list[Step], transitions: list[Transition], initial: Step):
        self.steps        = steps               # Lista de todos los pasos posibles
        self.transitions  = transitions         # Lista de todas las transiciones posibles
        self.active_steps = {initial}           # Comenzamos con el paso inicial activo
        self._stop_event  = Event()             # Evento para señalizar paro del hilo

    def start(self, cycle_time=0.1):
        """
        Inicia el hilo del GraFCET.
        cycle_time: tiempo en segundos entre cada iteración de ejecución.
        """
        def _run():
            logger.info("Grafcet iniciado")
            while not self._stop_event.is_set():
                # 1) Ejecutar acción de cada paso activo
                for step in list(self.active_steps):
                    step.action()

                # 2) Evaluar cada transición, en orden
                for t in self.transitions:
                    if t.source in self.active_steps and t.condition():
                        # Si la condición se cumple y fuente está activa:
                        logger.info(f"Transición {t.source.name} → {t.target.name}")
                        # Desactivar paso fuente
                        self.active_steps.remove(t.source)
                        # Activar paso destino
                        self.active_steps.add(t.target)
                        # Rompemos para que solo se dispare una transición por iteración
                        break

                # Esperar antes de la siguiente iteración
                time.sleep(cycle_time)

            logger.info("Grafcet detenido")

        # Ejecutar _run en un hilo daemon para que no bloquee la aplicación
        Thread(target=_run, daemon=True).start()

    def stop(self):
        """
        Señala al hilo que debe detenerse en la próxima iteración.
        """
        self._stop_event.set()

# -------------------------------------------------------------------
# Definición de acciones (funciones) para cada paso del GraFCET
# -------------------------------------------------------------------

def step_esperar_vehiculo():
    """
    Acción del paso "EsperarVehiculo".
    Se ejecuta mientras no se solicite ni entrada ni retirada. 
    Reinicia flags relacionados con lecturas y movimientos, pero
    NO toca current_image ni last_message, para que la matrícula
    permanezca visible hasta que haya que limpiarla explícitamente.
    """
    s.placa_leida         = False
    s.movimiento_ok       = False
    s.plaza_asignada      = None
    s.retira_plate        = None
    s.retira_plaza_idx    = None
    # NOTA: No borramos s.current_image ni s.last_message aquí

def step_leer_matricula():
    """
    Acción del paso "LeerMatricula".
    Se ejecuta tras pulsar "Introducir Vehículo". Realiza:
     1) Desactivar la señal de petición de entrada (s.start_requested = False).
     2) Elegir una imagen frontal aleatoria (o reusar current_image si ya está).
     3) Llamar a extract_plate para OCR.
     4) Guardar plate, orientation y decidir si es válido, duplicado o desconocido.
    """
    # Solo ejecutar una vez, deshabilitamos la petición
    s.start_requested = False

    # Si no hay imágenes frontales, no podemos procesar
    if not FRONTAL_IMAGES:
        logger.error("No hay imágenes frontales en %s", IMG_DIR)
        s.last_message = "RECHAZO"
        s.placa_leida = False
        return

    # Si no hay imagen seleccionada, elegimos una al azar
    if not s.current_image:
        ruta = random.choice(FRONTAL_IMAGES)
    else:
        ruta = s.current_image

    # Guardamos la ruta en current_image para usarla luego
    s.current_image = ruta
    logger.info("Leyendo matrícula de %s", os.path.basename(ruta))

    # Intentar extraer la matrícula y el ángulo
    try:
        plate, angle, _ = extract_plate(ruta, debug=False)
    except Exception as e:
        # Si hay error en OCR, rechazamos
        logger.error("Error en OCR de %s: %s", ruta, e)
        s.last_message  = "RECHAZADO"
        s.placa_leida   = False
        return

    # Guardamos los resultados
    s.plate       = plate
    s.orientation = detect_orientation(angle)

    # 1) Comprobar duplicado: si ya hay esa matrícula en el parking
    if plate != "UNKNOWN" and plate in parking.plate_to_idx:
        logger.warning("Matrícula duplicada: %s ya está en el parking", plate)
        s.last_message  = "DUPLICADO"
        s.placa_leida   = False
        return

    # 2) Si el OCR no devolvió nada legible, marcamos como "UNKNOWN"
    if plate == "UNKNOWN":
        logger.info("OCR no legible en %s", os.path.basename(ruta))
        s.last_message  = "RECHAZADO"
        s.placa_leida   = False
    else:
        # Matricula válida; guardamos estado de éxito
        logger.info("Matrícula leída: %s (%s)", plate, s.orientation)
        s.last_message  = "ADMITIDO"
        s.placa_leida   = True

def step_asignar_plaza():
    """
    Acción del paso "AsignarPlaza".
    Si hay una matrícula válida (s.placa_leida=True), solicita al ParkingManager
    que asigne una plaza. Si no hay plazas libres, marca "RECHAZADO". En caso contrario,
    guarda el índice de la plaza en s.plaza_asignada y almacena también la ruta de la
    imagen en plaza_image_map para usarla en futuros retiros.
    """
    if not s.placa_leida:
        # Si no se leyó placa válida, no asignamos nada
        s.plaza_asignada = None
        return

    # Intentar obtener un índice de plaza libre
    idx = parking.asignar_plaza(s.plate)
    if idx is None:
        # Parking completo => rechazo
        logger.error("Parking lleno, no se puede asignar a %s", s.plate)
        s.last_message    = "RECHAZADO"
        s.plaza_asignada = None
    else:
        # Placa asignada con éxito
        logger.info("Plaza %d asignada a %s", idx, s.plate)
        s.plaza_asignada = idx
        # Guardar la ruta de la imagen (current_image) asociada a esa plaza
        s.plaza_image_map[idx] = s.current_image

def step_mover_plataforma():
    """
    Acción del paso "MoverPlataforma".
    Inicia una simulación de movimiento (sleep de 1.5 s) antes de marcar
    que el movimiento ha terminado (s.movimiento_ok = True).
    Si no hay plaza asignada, no hace nada.
    """
    if s.plaza_asignada is None:
        s.movimiento_ok = False
        return

    # Reiniciar flag antes de la animación
    s.movimiento_ok = False

    def mover():
        # Simula el tiempo de movimiento de la plataforma
        time.sleep(1.5)
        s.movimiento_ok = True
        logger.info("Movimiento completado")

    # Ejecutar en hilo daemon para no bloquear
    Thread(target=mover, daemon=True).start()

def step_esperar_movimiento():
    """
    Acción del paso "EsperarMovimiento".
    No realiza ninguna acción activa; la transición de este paso se dispara
    cuando s.movimiento_ok == True (lo gestiona la transición).
    """
    pass

def step_retirar_vehiculo():
    """
    Acción del paso "RetirarVehiculo".
    Selecciona aleatoriamente una de las matrículas que están dentro del parking.
    Guarda en s.retira_plate y s.retira_plaza_idx el dato de qué coche retirar,
    marca s.last_message="RETIRADO". Además, para que la animación utilice la imagen
    correcta, actualiza s.current_image a la ruta almacenada en plaza_image_map.
    """
    placas = list(parking.plate_to_idx.keys())
    if not placas:
        # No hay coches dentro => rechazo
        logger.warning("No hay coches para retirar")
        s.last_message = "RECHAZADO"
        return

    # Elegir matrícula de la lista existente
    plate = random.choice(placas)
    idx   = parking.plate_to_idx[plate]
    s.retira_plate       = plate
    s.retira_plaza_idx   = idx
    s.last_message       = "RETIRADO"
    logger.info("Solicitada retirada de %s en plaza %d", plate, idx)

    # Usar la ruta guardada en plaza_image_map para esa plaza
    if idx in s.plaza_image_map:
        s.current_image = s.plaza_image_map[idx]

def step_liberar_plaza():
    """
    Acción del paso "LiberarPlaza".
    Si hay un coche marcado para retirar (s.retira_plate != None), libera la plaza
    en ParkingManager (parking.liberar_plaza), borra la entrada en plaza_image_map y
    resetea los flags correspondientes.
    """
    if s.retira_plate is not None:
        # Liberar plaza en el parking
        parking.liberar_plaza(s.retira_plate)
        logger.info("Plaza liberada para matrícula %s", s.retira_plate)
        # Eliminar mapeo de imagen asociado a esa plaza
        if s.retira_plaza_idx in s.plaza_image_map:
            del s.plaza_image_map[s.retira_plaza_idx]

    # Reiniciar variables de retirada
    s.retira_plate        = None
    s.retira_plaza_idx    = None
    s.retirada_solicitada = False

# -------------------------------------------------------------------
# Definición de pasos y transiciones del GraFCET
# -------------------------------------------------------------------

# Crear instancias de Step para cada etapa del proceso
S1 = Step("EsperarVehiculo",   action=step_esperar_vehiculo)
S2 = Step("LeerMatricula",     action=step_leer_matricula)
S3 = Step("AsignarPlaza",      action=step_asignar_plaza)
S4 = Step("MoverPlataforma",   action=step_mover_plataforma)
S5 = Step("EsperarMovimiento", action=step_esperar_movimiento)
S6 = Step("RetirarVehiculo",   action=step_retirar_vehiculo)
S7 = Step("LiberarPlaza",      action=step_liberar_plaza)

# Definir transiciones entre pasos, con condiciones basadas en el estado de 's'
transitions = [
    # De EsperarVehiculo a LeerMatricula cuando se pidió entrada (s.start_requested=True)
    Transition(S1, S2, lambda: s.start_requested),

    # De LeerMatricula de vuelta a EsperarVehiculo si la placa no fue leída (s.placa_leida=False)
    Transition(S2, S1, lambda: not s.placa_leida),

    # De LeerMatricula a AsignarPlaza si la placa fue leída con éxito (s.placa_leida=True)
    Transition(S2, S3, lambda: s.placa_leida),

    # De AsignarPlaza a MoverPlataforma si se ha asignado un índice de plaza
    Transition(S3, S4, lambda: s.plaza_asignada is not None),

    # De MoverPlataforma a EsperarMovimiento incondicionalmente (la acción marca movimiento_ok luego)
    Transition(S4, S5, lambda: True),

    # De EsperarMovimiento a EsperarVehiculo cuando s.movimiento_ok == True
    Transition(S5, S1, lambda: s.movimiento_ok),

    # De EsperarVehiculo a RetirarVehiculo cuando se pide retirada (s.retirada_solicitada=True)
    Transition(S1, S6, lambda: s.retirada_solicitada),

    # De RetirarVehiculo a LiberarPlaza incondicionalmente (se eligió coche para retirar)
    Transition(S6, S7, lambda: True),

    # De LiberarPlaza a EsperarVehiculo incondicionalmente (plaza ya liberada, ciclo completado)
    Transition(S7, S1, lambda: True),
]

class Controlador:
    """
    Clase que expone la interfaz para iniciar/parar el GraFCET
    y para solicitar entrada o retirada de vehículos.
    """
    def __init__(self):
        # Crear una instancia de GrafcetEngine con nuestros pasos y transiciones
        self.engine = GrafcetEngine(
            steps=[S1, S2, S3, S4, S5, S6, S7],
            transitions=transitions,
            initial=S1  # Paso inicial: "EsperarVehiculo"
        )

    def iniciar(self):
        """
        Arranca el GraFCET (lanza el hilo que ejecuta la lógica de pasos/transiciones).
        """
        self.engine.start()

    def parar(self):
        """
        Detiene el GraFCET solicitándole que pare el hilo la próxima iteración.
        """
        self.engine.stop()

    def solicitar_entrada(self):
        """
        Marca la señal para pedir la entrada de un vehículo:
        - Log de petición
        - s.start_requested = True para que GraFCET transicione a LeerMatricula
        """
        logger.info("Entrada solicitada")
        s.start_requested = True

    def solicitar_retiro(self):
        """
        Marca la señal para pedir la retirada de un vehículo:
        - Log de petición
        - s.retirada_solicitada = True para que GraFCET transicione a RetirarVehiculo
        """
        logger.info("Retirada solicitada")
        s.retirada_solicitada = True

# -------------------------------------------------------------------
# Bloque main para pruebas rápidas (no usado en la GUI final)
# -------------------------------------------------------------------
if __name__ == "__main__":
    c = Controlador()
    c.iniciar()
    time.sleep(0.5)
    c.solicitar_entrada()
    time.sleep(3)
    c.solicitar_retiro()
    time.sleep(2)
    c.parar()
