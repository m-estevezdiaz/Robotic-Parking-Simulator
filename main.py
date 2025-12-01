import tkinter as tk
from tkinter import Canvas, Frame, Button, Label, Text, END
from PIL import Image, ImageTk, ImageDraw, ImageFont
from controlador import Controlador, s
from utils import ParkingManager
import threading
import time
import os

class MainApp(tk.Tk):
    """
    Clase principal de la aplicación Tkinter para el simulador del parking robotizado.
    Hereda de tk.Tk para crear una ventana principal con múltiples paneles:
     - Canvas del parking (estanterías, semáforo, zona de entrada)
     - Zona de entrada para mostrar imagen + matrícula
     - Controles para "Introducir" y "Retirar" vehículos
     - Panel que muestra el paso GraFCET activo
     - Panel de información del sistema (último mensaje)
    """

    def __init__(self):
        super().__init__()  # Inicializa la ventana de Tkinter

        # Configuración básica de la ventana
        self.title("Simulador Parking Robotizado")
        self.configure(bg="#2C3E50")       # Fondo oscuro
        self.geometry("1000x750")          # Tamaño fijo de la ventana

        # --- Inicializar GraFCET y ParkingManager ---
        self.ctrl = Controlador()          # Controlador que maneja el GraFCET
        self.parking = ParkingManager()    # Gestor del estado interno del parking
        self.ctrl.iniciar()                # Arranca el GraFCET en segundo plano

        # Referencias a PhotoImage (para evitar que el recolector de basura
        # elimine las imágenes que se usan en los Canvas)
        self._entry_photo = None           # Foto que se muestra en la zona de entrada
        self._anim_photos = {}             # Diccionario para animaciones temporales
        # Aquí guardaremos también las imágenes rotadas de matrícula que se colocan en las plazas
        self._text_images = {}

        # 1) Crear el Canvas principal del parking
        self._create_parking_canvas()

        # 2) Panel “Zona de Entrada” (imagen + matrícula leída)
        self._create_entry_display()

        # 3) Panel de controles (“Introducir Vehículo” / “Retirar Vehículo”)
        self._create_control_panel()

        # 4) Panel “Paso GraFCET” para mostrar el paso actual
        self._create_grafcet_panel()

        # 5) Panel “Información del Sistema” para mostrar el último mensaje
        self._create_info_panel()

        # Bucle de actualización de la interfaz cada 100 ms
        # Llama a self._update_ui() de forma periódica
        self.after(100, self._update_ui)

    def _create_parking_canvas(self):
        """
        Crea un Frame y un Canvas donde se dibuja:
         - Estantería 1 (3×3 celdas) a la izquierda, rectángulos verdes en inicio
         - Zona de Entrada (franja gris) en el centro, etiqueta
         - Semáforo (círculo) sobre la franja gris
         - Estantería 2 (3×3 celdas) a la derecha
        Almacena en self._parking_rects el ID de cada rectángulo por índice de plaza.
        """
        frame = Frame(self, bg="#2C3E50")
        frame.place(x=10, y=10, width=620, height=400)

        # Título del panel
        Label(frame, text="Estado del Parking",
              bg="#2C3E50", fg="white", font=("Helvetica", 14)).pack(pady=5)

        # Canvas de 600×350 para dibujar estanterías y semáforo
        self.parking_canvas = Canvas(frame, bg="black", width=600, height=350)
        self.parking_canvas.pack()

        total_w = 600
        total_h = 350
        entrance_w = 160                              # Ancho de la zona de entrada
        shelf_w = (total_w - entrance_w) / self.parking.shelves
        rows = self.parking.rows                      # Número de filas por estantería (3)
        cols = self.parking.cols                      # Número de columnas por fila (3)

        self._parking_rects = {}  # Diccionario: índice de plaza → ID del rectángulo en el Canvas

        # — Dibujar Estantería 1 (índices 0..8) a la izquierda
        for r in range(rows):
            for c in range(cols):
                x0 = c * (shelf_w / cols)
                y0 = r * (total_h / rows)
                x1 = x0 + (shelf_w / cols)
                y1 = y0 + (total_h / rows)
                idx = r * cols + c  # Índice de plaza en la estantería 1
                rid = self.parking_canvas.create_rectangle(
                    x0, y0, x1, y1,
                    outline="white", fill="green"   # Inicio en verde (libre)
                )
                self._parking_rects[idx] = rid

        # — Dibujar Zona de Entrada (franja gris en el centro)
        x_ent0 = shelf_w
        x_ent1 = x_ent0 + entrance_w
        self.parking_canvas.create_rectangle(
            x_ent0, 0, x_ent1, total_h,
            outline="white", fill="#34495E"
        )
        # Etiqueta sobre la franja gris
        Label(frame, text="ZONA DE ENTRADA",
              bg="#34495E", fg="white", font=("Helvetica", 12)).place(
            x=x_ent0 + 10, y=total_h // 2 - 10
        )

        # — Dibujar Semáforo (círculo) justo encima de la franja gris
        sem_x = (x_ent0 + x_ent1) / 2
        sem_y = 10
        r = 15
        self.sem_id = self.parking_canvas.create_oval(
            sem_x - r, sem_y, sem_x + r, sem_y + 2*r,
            fill="gray", outline="white", width=2
        )

        # — Dibujar Estantería 2 (índices 9..17) a la derecha
        for r in range(rows):
            for c in range(cols):
                x0 = x_ent1 + c * (shelf_w / cols)
                y0 = r * (total_h / rows)
                x1 = x0 + (shelf_w / cols)
                y1 = y0 + (total_h / rows)
                idx = (rows * cols) + r * cols + c  # Índice de plaza en la estantería 2
                rid = self.parking_canvas.create_rectangle(
                    x0, y0, x1, y1,
                    outline="white", fill="green"   # Inicio en verde (libre)
                )
                self._parking_rects[idx] = rid

        # Guardar el centro de la zona de entrada (coordenadas x, y)
        self._entrance_center = ((x_ent0 + x_ent1) / 2, total_h / 2)

    def _create_entry_display(self):
        """
        Crea el panel derecho superior para mostrar:
         - Canvas con la imagen del coche que se está procesando (OCR)
         - Label con el texto de la matrícula o estado (“ADMITIDO”, etc.)
        """
        frame = Frame(self, bg="#2C3E50")
        frame.place(x=640, y=10, width=350, height=300)

        # Título del panel
        Label(frame, text="Zona de Entrada (Procesando)",
              bg="#2C3E50", fg="white", font=("Helvetica", 14)).pack(pady=5)

        # Canvas para la imagen (tamaño 330×200 aprox.)
        self.entry_canvas = Canvas(frame, bg="#34495E", width=330, height=200, bd=2, relief="ridge")
        self.entry_canvas.pack()
        self.entry_image_id = None  # ID de la imagen en el Canvas (inicialmente None)

        # Label para mostrar texto de matrícula o estado
        self.plate_label = Label(frame, text="", bg="#34495E", fg="white", font=("Helvetica", 12))
        self.plate_label.pack(pady=(5, 0))

    def _create_control_panel(self):
        """
        Crea el panel inferior con dos botones:
         - “Introducir Vehículo”  → llama a self._on_introducir()
         - “Retirar Vehículo”     → llama a self._on_retirar()
        """
        frame = Frame(self, bg="#34495E")
        frame.place(x=10, y=420, width=980, height=150)

        # Título del panel
        Label(frame, text="Controles",
              bg="#34495E", fg="white", font=("Helvetica", 14)).pack(pady=10)

        # Botón para introducir un vehículo
        btn_intro = Button(frame, text="Introducir Vehículo",
                           width=20, command=self._on_introducir)
        btn_intro.pack(side="left", padx=20, pady=10)

        # Botón para retirar un vehículo
        btn_retirar = Button(frame, text="Retirar Vehículo",
                             width=20, command=self._on_retirar)
        btn_retirar.pack(side="left", padx=20, pady=10)

    def _create_grafcet_panel(self):
        """
        Crea el panel medio-derecha que muestra el paso GraFCET actualmente activo.
        """
        frame = Frame(self, bg="#2C3E50")
        frame.place(x=640, y=320, width=350, height=100)

        # Título del panel
        Label(frame, text="Paso GraFCET Actual",
              bg="#2C3E50", fg="white", font=("Helvetica", 14)).pack(pady=5)

        # Label grande para mostrar el nombre del paso activo
        self.step_label = Label(frame, text="Esperando...",
                                bg="#1ABC9C", fg="white",
                                font=("Helvetica", 16), width=20, height=1)
        self.step_label.pack(pady=5)

    def _create_info_panel(self):
        """
        Crea el panel derecho inferior para mostrar el último mensaje de estado del sistema.
        """
        frame = Frame(self, bg="#2C3E50")
        frame.place(x=640, y=430, width=350, height=240)

        # Título del panel
        Label(frame, text="Información del Sistema",
              bg="#2C3E50", fg="white", font=("Helvetica", 14)).pack(pady=5)

        # Text widget para mostrar mensajes. Inicia como solo lectura.
        self.info_text = Text(frame, bg="#2C3E50", fg="white", font=("Helvetica", 12),
                              bd=1, relief="sunken")
        self.info_text.pack(fill="both", expand=True, pady=5)
        self.info_text.config(state=tk.DISABLED)

    def _log_info(self, message: str):
        """
        Borra el contenido anterior del widget de texto y escribe un nuevo mensaje.
        Se usa para mostrar el último estado (ADMITIDO, RECHAZADO, DUPLICADO, RETIRADO).
        """
        self.info_text.config(state=tk.NORMAL)     # Habilita edición temporal
        self.info_text.delete("1.0", END)          # Borra todo
        self.info_text.insert(END, message + "\n") # Inserta el nuevo mensaje
        self.info_text.config(state=tk.DISABLED)   # Vuelve a ponerlo en modo solo lectura

    def _on_introducir(self):
        """
        Callback del botón “Introducir Vehículo”.
        Forza a que se elija aleatoriamente una nueva imagen (s.current_image = None)
        y solicita al controlador la entrada (s.start_requested = True).
        """
        s.current_image = None
        self.ctrl.solicitar_entrada()

    def _on_retirar(self):
        """
        Callback del botón “Retirar Vehículo”.
        Solicita al controlador la retirada (s.retirada_solicitada = True).
        """
        self.ctrl.solicitar_retiro()

    def _update_ui(self):
        """
        Método que se llama cada ~100 ms para actualizar la UI. Realiza:
         1) Mostrar o limpiar la imagen en “Zona de Entrada” y actualizar la matrícula o estado
         2) Colorear cada celda del parking (verde si libre, rojo si ocupada)
         3) Lanzar animaciones de entrada→plaza o plaza→entrada según el estado de s
         4) Actualizar el semáforo (verde si el paso activo es “EsperarVehiculo”, rojo en otros)
         5) Mostrar el nombre del paso GraFCET activo
         6) Mostrar en el panel de info el último mensaje de estado (ya se hace más arriba)

        Finalmente, vuelve a llamarse a sí mismo con after(100) para el bucle infinito.
        """

        # ==========================
        # 1) Mostrar/limpiar imagen en “Zona de Entrada” y actualizar Matrícula/Estado
        img_path = getattr(s, 'current_image', None)
        if img_path and os.path.exists(img_path):
            # Si hay una imagen válida, cargarla y redimensionarla al tamaño del Canvas
            w_e = self.entry_canvas.winfo_width()
            h_e = self.entry_canvas.winfo_height()
            img = Image.open(img_path).resize((w_e, h_e))
            self._entry_photo = ImageTk.PhotoImage(img)

            if self.entry_image_id is None:
                # Crear la imagen por primera vez
                self.entry_image_id = self.entry_canvas.create_image(
                    0, 0, anchor='nw', image=self._entry_photo
                )
            else:
                # Si ya existía, solo actualizarla
                self.entry_canvas.itemconfig(self.entry_image_id, image=self._entry_photo)
        else:
            # Si no hay imagen, borrarla del Canvas si existía
            if self.entry_image_id is not None:
                self.entry_canvas.delete(self.entry_image_id)
                self.entry_image_id = None

        # Dependiendo de s.last_message, actualizamos la Label de texto y el panel de info
        if s.last_message == "ADMITIDO":
            self.plate_label.config(text=f"Matrícula: {s.plate}", fg="lime")
            self._log_info(f"[ADMITIDO] {s.plate}")
        elif s.last_message == "RECHAZADO":
            self.plate_label.config(text="Rechazado", fg="red")
            self._log_info("[RECHAZADO] Matrícula no válida o parking lleno")
        elif s.last_message == "DUPLICADO":
            self.plate_label.config(text=f"Duplicado: {s.plate}", fg="orange")
            self._log_info(f"[DUPLICADO] {s.plate} ya dentro")
        elif s.last_message == "RETIRADO":
            self.plate_label.config(text=f"Retirado: {s.retira_plate}", fg="yellow")
            self._log_info(f"[RETIRADO] {s.retira_plate}")
        else:
            # Si no hay un mensaje nuevo, mantenemos el texto anterior
            pass

        # ==========================
        # 2) Colorear celdas del parking (verde si libre, rojo si ocupada)
        estado = self.parking.estado_parking()  # Devuelve lista de dicts con 'free' y 'plate'
        for idx, cell in enumerate(estado):
            rid = self._parking_rects[idx]
            color = "green" if cell["free"] else "red"
            self.parking_canvas.itemconfig(rid, fill=color)

        # ==========================
        # 3) Animaciones de movimiento
        # Para cada plaza, si coincide con s.plaza_asignada y s.movimiento_ok, animar entrada→plaza
        # Si coincide con s.retira_plaza_idx y s.retirada_solicitada, animar plaza→entrada
        for idx, cell in enumerate(estado):
            if idx == s.plaza_asignada and s.movimiento_ok:
                self._animate_entry_to_parking(idx)
            if idx == s.retira_plaza_idx and s.retirada_solicitada:
                self._animate_parking_to_entry(idx)

        # ==========================
        # 4) Actualizar semáforo: verde si estamos en “EsperarVehiculo”, rojo en otro caso
        active = next(iter(self.ctrl.engine.active_steps))  # Obtiene el paso activo
        if active.name == "EsperarVehiculo":
            self.parking_canvas.itemconfig(self.sem_id, fill="green")
        else:
            self.parking_canvas.itemconfig(self.sem_id, fill="red")

        # ==========================
        # 5) Mostrar el paso GraFCET activo en la etiqueta correspondiente
        self.step_label.config(text=active.name)

        # ==========================
        # 6) (El panel de información ya se actualiza arriba según s.last_message)

        # Llamar de nuevo en unos 100 ms
        self.after(100, self._update_ui)

    def _animate_entry_to_parking(self, idx):
        """
        Anima el desplazamiento de la imagen desde la zona de entrada hasta la plaza 'idx'.
        Una vez terminada la animación, dibuja la matrícula en la diagonal de la celda:
         - Usa tamaño de fuente 16, color blanco, rotada 45°.
        Finalmente resetea s.plaza_asignada para no volver a animar la misma plaza.
        """
        key = f"in_{idx}"
        # Si ya estamos animando la misma plaza, no hacer nada
        if getattr(self, key, False):
            return
        # Si no hay imagen seleccionada, no animamos
        if not s.current_image:
            return

        setattr(self, key, True)  # Señal que indica que la animación está en curso

        # Obtener coordenadas de la plaza destino en el Canvas
        rid = self._parking_rects[idx]
        coords = self.parking_canvas.coords(rid)  # [x0, y0, x1, y1]
        x0, y0, x1, y1 = coords
        w = x1 - x0  # ancho de la plaza
        h = y1 - y0  # alto de la plaza

        # Punto de partida: centro de la zona de entrada
        x_ent, y_ent = self._entrance_center

        # Cargar la imagen actual y redimensionarla al tamaño (w, h) de la plaza
        img = Image.open(s.current_image).resize((int(w), int(h)))
        photo = ImageTk.PhotoImage(img)
        self._anim_photos[f'in_{idx}'] = photo  # Guardar referencia para evitar GC

        # Crear la imagen animada inicialmente en el centro de la entrada
        img_id = self.parking_canvas.create_image(
            x_ent - w/2, y_ent - h/2, anchor='nw', image=photo
        )

        def animate():
            """
            Función que mueve la imagen en pequeños pasos desde la entrada hasta la plaza,
            en ~20 iteraciones, durmiendo 0.1 s entre cada paso.
            """
            steps = 20
            for i in range(steps):
                # Interpolación lineal de coordenadas
                xn = (x_ent - w/2) + (x0 - (x_ent - w/2)) * (i + 1) / steps
                yn = (y_ent - h/2) + (y0 - (y_ent - h/2)) * (i + 1) / steps
                self.parking_canvas.coords(img_id, xn, yn)
                time.sleep(0.1)

            # Al terminar la animación, eliminar la imagen flotante
            self.parking_canvas.delete(img_id)
            setattr(self, key, False)

            # — Crear la imagen rotada de la matrícula y dibujarla en la plaza —
            plate = s.plate  # Matrícula asociada

            # Crear un objeto ImageFont de tamaño 16
            font = ImageFont.truetype("arial.ttf", 16)

            # Para obtener el ancho y alto del texto, usamos un dummy:
            dummy_img = Image.new("RGBA", (1, 1))
            draw_dummy = ImageDraw.Draw(dummy_img)
            bbox = draw_dummy.textbbox((0, 0), plate, font=font)
            text_w = bbox[2] - bbox[0]
            text_h = bbox[3] - bbox[1]

            # Crear un lienzo transparente lo suficientemente grande para rotar
            canvas_text = Image.new("RGBA", (text_w * 2, text_h * 2), (0, 0, 0, 0))
            draw = ImageDraw.Draw(canvas_text)
            # Escribir el texto en el centro del lienzo
            draw.text((text_w / 1.5, text_h / 1.5), plate, font=font, fill="white")
            # Rotar 45° y expandir dimensiones
            rot = canvas_text.rotate(45, expand=True)
            tkimg = ImageTk.PhotoImage(rot)
            self._text_images[idx] = tkimg  # Guardar referencia para evitar GC

            # Calcular el centro de la plaza para posicionar el texto
            cx = x0 + w / 2
            cy = y0 + h / 2
            # Dibujar la imagen rotada centrada en la plaza
            text_id = self.parking_canvas.create_image(cx, cy, image=tkimg)
            # Guardar el ID para poder borrarlo al retirar el vehículo
            self._text_images[f"text_id_{idx}"] = text_id

            # Reset de la señal para no volver a animar la misma plaza
            s.plaza_asignada = None

        # Lanzar la función de animación en un hilo daemon
        threading.Thread(target=animate, daemon=True).start()

    def _animate_parking_to_entry(self, idx):
        """
        Anima el desplazamiento de la imagen desde la plaza 'idx' hasta el centro de la zona de entrada.
        Antes de animar, borra la matrícula (imagen rotada) de la plaza para dejarla libre.
        """
        key = f"out_{idx}"
        # Si ya estamos animando la misma plaza, no hacer nada
        if getattr(self, key, False):
            return
        # Si no hay imagen (s.current_image), no animar
        if not s.current_image:
            return

        setattr(self, key, True)  # Señal que indica que la animación de salida está en curso

        # Obtener coordenadas de la plaza en el Canvas
        rid = self._parking_rects[idx]
        coords = self.parking_canvas.coords(rid)  # [x0, y0, x1, y1]
        x0, y0, x1, y1 = coords
        w = x1 - x0
        h = y1 - y0

        # Borrar inmediatamente la matrícula (imagen rotada) de la plaza
        if f"text_id_{idx}" in self._text_images:
            self.parking_canvas.delete(self._text_images[f"text_id_{idx}"])
            del self._text_images[f"text_id_{idx}"]
            del self._text_images[idx]

        # Preparar la imagen redimensionada para moverla
        img = Image.open(s.current_image).resize((int(w), int(h)))
        photo = ImageTk.PhotoImage(img)
        self._anim_photos[f'out_{idx}'] = photo  # Guardar referencia para evitar GC

        # Insertar la imagen en la posición inicial (la plaza)
        img_id = self.parking_canvas.create_image(
            x0, y0, anchor='nw', image=photo
        )

        # Punto destino: centro de la zona de entrada
        x_ent, y_ent = self._entrance_center

        def animate():
            """
            Función que mueve la imagen en ~20 pasos desde la plaza hasta la entrada
            """
            steps = 20
            for i in range(steps):
                xn = x0 + ((x_ent - w/2) - x0) * (i + 1) / steps
                yn = y0 + ((y_ent - h/2) - y0) * (i + 1) / steps
                self.parking_canvas.coords(img_id, xn, yn)
                time.sleep(0.1)

            # Al terminar la animación, eliminar la imagen flotante y resetear señales
            self.parking_canvas.delete(img_id)
            setattr(self, key, False)
            s.retira_plaza_idx = None
            s.retirada_solicitada = False

        # Lanzar la animación en un hilo daemon
        threading.Thread(target=animate, daemon=True).start()


if __name__ == "__main__":
    # Instanciar y ejecutar la aplicación Tkinter
    app = MainApp()
    app.mainloop()
