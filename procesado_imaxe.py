"""
Módulo de procesamiento con PaddleOCR + contornos + logs detallados.

Requisitos:
    pip install paddleocr opencv-python pillow numpy pyyaml
"""

import os
import sys
import re
import numpy as np
import cv2
from PIL import Image
from paddleocr import PaddleOCR
from utils import logger

# -------------------------------------------------------------------
# Inicialización del detector OCR
# -------------------------------------------------------------------

# Creamos una instancia de PaddleOCR configurada para:
# - use_angle_cls=True: detectar orientación de texto
# - lang='en': idioma inglés (háptico para matrículas)
# - det=True, rec=True: habilitar detección y reconocimiento de texto
ocr = PaddleOCR(use_angle_cls=True, lang='en', det=True, rec=True)

# -------------------------------------------------------------------
# Constantes y expresiones regulares
# -------------------------------------------------------------------

# Expresión regular para validar matrículas españolas: 4 dígitos seguidos de 3 letras mayúsculas
PLATE_RE = re.compile(r'^\d{4}[A-Z]{3}$')

# Mapeos bidireccionales para corregir confusiones entre letras y dígitos
LETTER2DIGIT = {
    'O': '0', 'Q': '0',
    'I': '1', 'L': '1',
    'Z': '2', 'S': '5',
    'B': '8'
}
DIGIT2LETTER = {v: k for k, v in LETTER2DIGIT.items()}

# Umbral mínimo de confianza OCR para aceptar un resultado
CONF_THRESHOLD = 0.6

# Carpeta donde guardaremos recortes (ROI) para depuración
DEBUG_DIR = 'debug_rois'
os.makedirs(DEBUG_DIR, exist_ok=True)

# -------------------------------------------------------------------
# Funciones auxiliares
# -------------------------------------------------------------------

def load_image(path: str):
    """
    Carga una imagen desde disco usando PIL y la convierte a formato BGR de OpenCV.
    Si falla, retorna None e imprime un error en el log.
    """
    try:
        pil = Image.open(path).convert('RGB')
        return cv2.cvtColor(np.array(pil), cv2.COLOR_RGB2BGR)
    except Exception as e:
        logger.error('Error cargando %s: %s', path, e)
        return None


def normalize_plate(text: str) -> str:
    """
    Normaliza el texto que devuelve el OCR:
     - Elimina espacios y pasa a mayúsculas.
     - Si la longitud no es 7, retorna cadena vacía (invalidación temprana).
     - Para los primeros 4 caracteres (dígitos), convierte letras equivocadas → dígitos.
     - Para los últimos 3 caracteres (letras), convierte dígitos → letras.
     - Devuelve la matrícula formateada si coincide con PLATE_RE, o cadena vacía.
    """
    t = text.replace(' ', '').upper()
    if len(t) != 7:
        return ''

    # Primera parte: tratar como dígitos
    first = []
    for ch in t[:4]:
        if ch.isdigit():
            first.append(ch)
        else:
            # Si es letra, intentar mapearla a dígito
            first.append(LETTER2DIGIT.get(ch, '?'))

    # Segunda parte: tratar como letras
    second = []
    for ch in t[4:]:
        if ch.isalpha():
            second.append(ch)
        else:
            # Si es dígito, mapearlo a letra equivocada inversa
            second.append(DIGIT2LETTER.get(ch, '?'))

    result = ''.join(first + second)
    # Verificar que cumple la expresión regular de matrícula
    return result if PLATE_RE.match(result) else ''


def detect_orientation(angle: float = None) -> str:
    """
    Dado un ángulo en grados (retornado por cv2.minAreaRect), decide si
    la matrícula está 'frontal' (poco inclinada) o 'torcido' (inclinación > 15°).
    - Si angle es None, se asume frontal.
    - Ajusta valores para que el tilt quede entre 0 y 90.
    """
    if angle is None:
        return 'frontal'
    # Ajustar ángulo a un valor entre -90 y +90
    tilt = abs(angle if abs(angle) <= 90 else angle - 180)
    return 'torcido' if tilt > 15 else 'frontal'

# -------------------------------------------------------------------
# Funciones de detección de ROI de placa y extracción OCR
# -------------------------------------------------------------------

def detect_plate_roi(img, debug=False):
    """
    Busca la región de interés (ROI) de la placa en la imagen:
     1) Convierte a gris, ecualiza e iguala histograma.
     2) Aplica filtro bilateral para suavizar sin perder bordes.
     3) Umbralización adaptativa (blanco/negro) e inversión para destacar contornos.
     4) Cierre morfológico para unir regiones cercanas.
     5) Encuentra contornos externos con findContours.
     6) Itera sobre los 20 contornos más grandes, aproximándolos con approxPolyDP.
     7) Si un contorno aproximado tiene 4 vértices y una relación de aspecto entre 2 y 6,
        se asume como posible placa:
         - Se obtiene el rectángulo mínimo rotado con minAreaRect.
         - Se calcula la transformada perspectiva para corregir su forma.
         - Se retorna el recorte (ROI) y el ángulo de rotación.
        Si debug=True, guarda ese ROI en DEBUG_DIR y loguea el ángulo.
    Si no se encuentra ninguna placa válida, retorna (None, None).
    """
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    gray = cv2.equalizeHist(gray)  # Mejora contraste
    gray = cv2.bilateralFilter(gray, 11, 17, 17)  # Suavizado con preservación de bordes

    # Umbralización adaptativa invertida
    thresh = cv2.adaptiveThreshold(gray, 255,
                                   cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY_INV,
                                   31, 15)

    # Cierre morfológico para llenar pequeños huecos
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (5, 5))
    closed = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, kernel, iterations=2)

    # Obtener contornos
    cnts, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)

    # Iterar sobre los contornos más grandes (por área)
    for idx, c in enumerate(sorted(cnts, key=cv2.contourArea, reverse=True)[:20]):
        peri = cv2.arcLength(c, True)
        approx = cv2.approxPolyDP(c, 0.02 * peri, True)
        # Si la aproximación tiene 4 vértices (posible rectángulo)
        if len(approx) == 4:
            rect = cv2.minAreaRect(approx)  # Rectángulo mínimo rotado
            w, h = map(int, rect[1])       # Ancho y alto del rectángulo
            ar = w / float(h or 1)         # Relación de aspecto

            # Validar relación de aspecto típica de placa (entre 2 y 6)
            if h == 0 or ar < 2 or ar > 6:
                continue

            # Obtener puntos de la caja y preparar transformada perspectiva
            box = cv2.boxPoints(rect).astype('float32')
            dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype='float32')
            M = cv2.getPerspectiveTransform(box, dst)
            roi = cv2.warpPerspective(img, M, (w, h))
            angle = rect[-1]  # Ángulo de rotación reportado por minAreaRect

            if debug:
                # Guardar ROI en disco para depuración
                path = os.path.join(DEBUG_DIR, f'roi_{idx}.png')
                cv2.imwrite(path, roi)
                logger.debug('ROI %d saved angle=%.1f', idx, angle)

            return roi, angle

    # Si no se encontró ninguna región válida
    return None, None


def ocr_plate(img, debug=False):
    """
    Recibe un recorte (ROI) de la placa o la imagen completa, y realiza OCR con PaddleOCR:
     1) Convierte BGR (OpenCV) a RGB (PIL/PaddleOCR).
     2) Llama a ocr.ocr() y recibe una lista de 'pages'.
     3) Filtra ítems con confianza < CONF_THRESHOLD.
     4) Normaliza cada texto detectado con normalize_plate.
     5) Si tras la normalización coincide con PLATE_RE, calcula ángulo de la caja
        y el bounding box [x1, y1, x2, y2].
     6) Agrega candidatos válidos a la lista con (norm, angle, conf, bbox).
    Retorna la lista de candidatos (posiblemente vacía).
    """
    rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
    try:
        pages = ocr.ocr(rgb, cls=True) or []

        candidates = []
        for page in pages:
            for box, rec in page:
                text, conf = rec
                # Filtrar resultados con confidencia baja
                if conf < CONF_THRESHOLD:
                    continue

                # Normalizar texto para validarlo como matrícula
                norm = normalize_plate(text)
                if not norm:
                    continue

                # Ordenar dos primeros puntos por coordenada y calcular ángulo
                pts = sorted(box, key=lambda p: p[1])  # ordenar por y
                (x1, y1), (x2, y2) = pts[0], pts[1]
                angle = float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))

                # Calcular bounding box en coordenadas enteras
                xs, ys = zip(*box)
                bbox = (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))

                candidates.append((norm, angle, conf, bbox))

        return candidates

    except Exception as e:
        logger.error('OCR error: %s', e)
        return []


def extract_plate(path: str, debug: bool = False):
    """
    Función principal para extraer la matrícula de una imagen en disco:
     1) Carga la imagen con load_image(path).
     2) Llama a detect_plate_roi para intentar aislar la placa.
         - Si detect_plate_roi retorna (roi, angle), hace OCR sobre el ROI.
         - Si el ROI produce candidatos, elige el de mayor confianza.
     3) Si no hay ROI válido o no detecta candidatos, hace OCR sobre la imagen completa.
     4) Retorna:
         - plate: cadena normalizada o 'UNKNOWN' si no se encontró nada
         - angle: ángulo de la placa o None
         - bbox: coordenadas del bounding box de la detección o None
    """
    img = load_image(path)
    if img is None:
        return 'UNKNOWN', None, None

    # Intentar detectar ROI de placa
    roi, angle = detect_plate_roi(img, debug)
    if roi is not None:
        c = ocr_plate(roi, debug)
        if c:
            # Seleccionar candidato con mayor confianza
            plate, _, _, bbox = max(c, key=lambda x: x[2])
            logger.info('ROI detect: %s', plate)
            return plate, angle, bbox

    # Si no se obtuvo ROI válido, hacer OCR sobre la imagen completa
    c = ocr_plate(img, debug)
    if c:
        plate, angle, _, bbox = max(c, key=lambda x: x[2])
        logger.info('Full detect: %s', plate)
        return plate, angle, bbox

    # Si no se detectó nada válido, marcar como UNKNOWN
    return 'UNKNOWN', None, None


# -------------------------------------------------------------------
# Bloque principal para pruebas interactivas (con ventana OpenCV)
# -------------------------------------------------------------------

if __name__ == '__main__':
    import glob
    from utils import logger

    # Buscar todas las imágenes .jpg en la carpeta Imaxes_coches
    paths = glob.glob(os.path.join('Imaxes_coches', '*.jpg'))
    if not paths:
        logger.error('No images')
        sys.exit(1)

    # Iterar sobre cada imagen y mostrar resultado con recuadro y texto
    for p in sorted(paths):
        plate, ang, bbox = extract_plate(p, debug=True)
        img = load_image(p)

        if bbox:
            x1, y1, x2, y2 = bbox
            # Dibujar rectángulo verde alrededor de la placa
            cv2.rectangle(img, (x1, y1), (x2, y2), (0, 255, 0), 2)
            # Determinar texto a mostrar: matrícula + orientación
            txt = f"{plate} ({detect_orientation(ang)})"
            cv2.putText(img, txt, (x1, max(y1 - 10, 0)),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 255, 0), 2)
        else:
            # Si no se encontró ningún bbox, poner texto en la esquina
            cv2.putText(img, plate, (50, 50),
                        cv2.FONT_HERSHEY_SIMPLEX, 1, (0, 0, 255), 2)

        # Mostrar la imagen en una ventana OpenCV con el nombre del archivo
        cv2.imshow(os.path.basename(p), img)
        cv2.waitKey(0)

    cv2.destroyAllWindows()
