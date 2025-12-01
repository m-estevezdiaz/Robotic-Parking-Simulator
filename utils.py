import os
import yaml
import logging

# -------------------------------------------------------------------
# Función para cargar el archivo de configuración YAML (config.yaml)
# -------------------------------------------------------------------
def load_config(path='config.yaml'):
    """
    Abre y parsea el archivo 'config.yaml' utilizando yaml.safe_load.
    Se especifica encoding='utf-8' al abrir el fichero para evitar errores
    de decodificación de caracteres especiales en Windows (cp1252).
    Retorna un diccionario con toda la configuración.
    """
    with open(path, 'r', encoding='utf-8') as f:
        return yaml.safe_load(f)

# Cargar la configuración en la variable global 'config'
config = load_config()

# -------------------------------------------------------------------
# Configurar el logger 'parking' (registro de mensajes de depuración/información)
# -------------------------------------------------------------------
logger = logging.getLogger('parking')

# Obtener el nivel de logging (DEBUG, INFO, WARNING, etc.) desde config.yaml
level = getattr(
    logging,
    config.get('logging', {}).get('level', 'INFO')
)
logger.setLevel(level)

# Crear un handler que escribe logs en la salida estándar (StreamHandler)
ch = logging.StreamHandler()
ch.setLevel(level)

# Formato de los mensajes de log: [YYYY-MM-DD HH:MM:SS] NIVEL: mensaje
formatter = logging.Formatter(
    '[%(asctime)s] %(levelname)s: %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
ch.setFormatter(formatter)
logger.addHandler(ch)

# -------------------------------------------------------------------
# Clase ParkingManager: gestiona el estado interno del parking
# -------------------------------------------------------------------
class ParkingManager:
    def __init__(self):
        """
        Constructor de ParkingManager.
        Lee de 'config' la sección 'parking' para determinar:
          - Número de estanterías (shelves)
          - Filas por estantería (rows_per_shelf)
          - Columnas por fila   (cols_per_row)
        Inicializa:
          - self.total: total de plazas = shelves * rows_per_shelf * cols_per_row
          - self.cells: lista de diccionarios, uno por plaza, con:
                {'free': True, 'plate': None}
          - self.plate_to_idx: diccionario que mapea matrícula → índice de plaza
        Finalmente envía un mensaje DEBUG indicando la inicialización.
        """
        p = config.get('parking', {})  # Obtener sub-diccionario 'parking' del YAML
        self.shelves = p.get('shelves', 1)
        self.rows = p.get('rows_per_shelf', 1)
        self.cols = p.get('cols_per_row', 1)
        self.total = self.shelves * self.rows * self.cols

        # Inicializar cada celda como libre y sin matrícula asignada
        self.cells = [{'free': True, 'plate': None} for _ in range(self.total)]
        # Diccionario vacío inicialmente: cuando se asigne placa, añadiremos {plate: idx}
        self.plate_to_idx = {}

        logger.debug(
            'Parking inicializado: %d plazas (%dx%dx%d)',
            self.total, self.shelves, self.rows, self.cols
        )

    def asignar_plaza(self, plate: str):
        """
        Intenta asignar una plaza libre a la matrícula 'plate':
         1) Si ya existe en plate_to_idx (duplicado), emite WARNING y retorna None.
         2) Recorre self.cells en orden y busca la primera con 'free': True.
         3) Marca esa plaza como ocupada ('free': False, 'plate': plate).
         4) Guarda en plate_to_idx[plate] = idx y emite INFO.
         5) Retorna el índice de la plaza asignada.
         Si no queda ninguna libre, emite ERROR y retorna None.
        """
        # 1) Duplicado: si la matrícula ya está asignada
        if plate in self.plate_to_idx:
            logger.warning('Duplicado: %s ya asignada', plate)
            return None

        # 2) Buscar primera plaza libre
        for idx, cell in enumerate(self.cells):
            if cell['free']:
                # 3) Marcarla como ocupada
                cell['free'] = False
                cell['plate'] = plate
                # 4) Guardar mapeo placa → índice
                self.plate_to_idx[plate] = idx
                logger.info('Plaza %d asignada a %s', idx, plate)
                return idx

        # 5) Si no se encontró ninguna plaza libre
        logger.error('Parking lleno, no hay plazas para %s', plate)
        return None

    def liberar_plaza(self, plate: str):
        """
        Libera la plaza ocupada por la matrícula 'plate':
         1) Busca en plate_to_idx el índice asociado a 'plate'.
         2) Si no existe (no había plaza para esa matrícula), emite ERROR y retorna None.
         3) Si existe, marca esa plaza como libre ('free': True, 'plate': None).
         4) Elimina la entrada de plate_to_idx.
         5) Emite INFO indicando plaza liberada y retorna el índice.
        """
        idx = self.plate_to_idx.get(plate)
        if idx is None:
            # No existe una plaza ocupada por esa matrícula
            logger.error('No existe plaza para %s', plate)
            return None

        # Marcar la plaza como libre nuevamente
        self.cells[idx]['free'] = True
        self.cells[idx]['plate'] = None

        # Eliminar el mapeo de plate_to_idx
        del self.plate_to_idx[plate]

        logger.info('Plaza %d liberada (matrícula %s)', idx, plate)
        return idx

    def estado_parking(self):
        """
        Retorna una lista de copias de los estados de cada celda (diccionarios),
        para no exponer la lista interna directamente. Cada elemento es:
          {'free': True/False, 'plate': matrícula o None}
        """
        return [cell.copy() for cell in self.cells]
