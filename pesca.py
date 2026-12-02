#!/usr/bin/env python3
"""Pesca: buscador de archivos rápido, sin dependencias externas."""
import fnmatch
import os
import queue
import subprocess
import threading
import time
import tkinter as tk
import unicodedata
from tkinter import filedialog, messagebox, ttk
from typing import NamedTuple

HOME = os.path.expanduser("~")
CATEGORIAS = {
    "Imágenes": "jpg jpeg png gif webp bmp tiff svg heic",
    "Videos": "mp4 mkv avi mov wmv webm",
    "Audio": "mp3 wav flac m4a ogg opus",
    "Documentos": "pdf doc docx txt md odt ods xls xlsx ppt pptx csv",
    "Código": "py sh c h cpp rs go js ts html css json toml",
    "Comprimidos": "zip tar gz xz bz2 7z rar",
}
IGNORADAS = {"node_modules", "__pycache__", "site-packages"}
TAMANOS = {"Cualquier tamaño": 0, "Más de 1 MB": 10**6, "Más de 10 MB": 10**7,
           "Más de 100 MB": 10**8, "Más de 1 GB": 10**9}
FECHAS = {"Cualquier fecha": 0, "Últimas 24 horas": 1, "Última semana": 7,
          "Último mes": 30, "Último año": 365}
MAX_FILAS = 5000  # Tk se vuelve lento con muchas más


class Archivo(NamedTuple):
    nombre: str
    ruta: str
    tamano: int
    fecha: float


def normalizar(texto):
    """Minúsculas y sin tildes: 'Canción' coincide con 'cancion'. La ñ se conserva."""
    salida = []
    for c in unicodedata.normalize("NFD", texto.casefold()):
        if not unicodedata.combining(c) or (c == "\u0303" and salida[-1:] == ["n"]):
            salida.append(c)
    return unicodedata.normalize("NFC", "".join(salida))


def crear_filtro(consulta):
    """Todas las palabras deben aparecer; con * o ? se usa como comodín."""
    # "[[]" hace que fnmatch trate "[" como texto normal
    terminos = [t.replace("[", "[[]") if "*" in t or "?" in t else t
                for t in normalizar(consulta).split()]

    def coincide(nombre):
        n = normalizar(nombre)
        return all(fnmatch.fnmatchcase(n, t) if "*" in t or "?" in t else t in n
                   for t in terminos)
    return coincide


def buscar(carpetas, extensiones=(), consulta="", tamano_min=0, dias=0,
           ocultos=False, cancelar=None, al_fallar=None):
    """Genera los Archivo que cumplen los filtros. No sigue enlaces simbólicos.

    al_fallar(ruta, error) recibe cada ruta que no se pudo leer.
    """
    coincide = crear_filtro(consulta)
    sufijos = tuple("." + e.lower().lstrip(".") for e in extensiones)
    desde = time.time() - dias * 86400 if dias else 0
    pendientes = [os.path.realpath(c) for c in carpetas]
    vistas = set()  # evita repetir si una carpeta está dentro de otra
    while pendientes:
        carpeta = pendientes.pop()
        if carpeta in vistas:
            continue
        vistas.add(carpeta)
        try:
            with os.scandir(carpeta) as entradas:
                for e in entradas:
                    if cancelar and cancelar.is_set():
                        return
                    if not ocultos and e.name.startswith("."):
                        continue
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if e.name not in IGNORADAS:
                                pendientes.append(e.path)
                            continue
                        if not e.is_file(follow_symlinks=False):
                            continue
                        if sufijos and not e.name.lower().endswith(sufijos):
                            continue
                        if not coincide(e.name):
                            continue
                        s = e.stat(follow_symlinks=False)
                    except OSError as error:
                        if al_fallar:
                            al_fallar(e.path, error)
                        continue
                    if s.st_size >= tamano_min and s.st_mtime >= desde:
                        yield Archivo(e.name, e.path, s.st_size, s.st_mtime)
        except OSError as error:  # sin permiso, disco o carpeta desaparecida
            if al_fallar:
                al_fallar(carpeta, error)


def tamano_legible(n):
    for unidad in ("B", "KB", "MB", "GB"):
        if n < 1000:
            return f"{n:.0f} {unidad}" if unidad == "B" else f"{n:.1f} {unidad}"
        n /= 1000
    return f"{n:.1f} TB"


def fecha_legible(marca):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(marca))
    except (OverflowError, ValueError, OSError):
        return "?"


class Pesca:
    COLUMNAS = (("nombre", "Nombre", 260), ("carpeta", "Carpeta", 360),
                ("tamano", "Tamaño", 90), ("fecha", "Modificado", 130))

    def __init__(self, root):
        self.root = root
        root.title("Pesca")
        root.geometry("1100x680")
        root.minsize(850, 520)
        self.resultados = []
        self.filas = {}
        self.cancelar = None
        self.orden = ("fecha", True)
        self.carpetas = {}
        self.categorias = {}
        self._crear_interfaz()
        for nombre in ("Escritorio", "Descargas", "Documentos", "Imágenes",
                       "Música", "Vídeos"):
            ruta = os.path.join(HOME, nombre)
            if os.path.isdir(ruta):
                self._agregar_carpeta(nombre, ruta)

    def _crear_interfaz(self):
        izq = ttk.Frame(self.root, padding=10)
        izq.pack(side="left", fill="y")
        ttk.Label(izq, text="Carpetas").pack(anchor="w")
        self.marco_carpetas = ttk.Frame(izq)
        self.marco_carpetas.pack(anchor="w", fill="x")
        ttk.Button(izq, text="Añadir carpeta…",
                   command=self.elegir_carpeta).pack(anchor="w", pady=4)

        ttk.Label(izq, text="Tipos (ninguno = todos)").pack(anchor="w", pady=(10, 0))
        for nombre in CATEGORIAS:
            self.categorias[nombre] = var = tk.BooleanVar()
            ttk.Checkbutton(izq, text=nombre, variable=var).pack(anchor="w")
        ttk.Label(izq, text="Otras extensiones").pack(anchor="w", pady=(6, 0))
        self.extra = tk.StringVar()
        ttk.Entry(izq, textvariable=self.extra).pack(fill="x")

        self.tamano = tk.StringVar(value=next(iter(TAMANOS)))
        self.fecha = tk.StringVar(value=next(iter(FECHAS)))
        for var, opciones in ((self.tamano, TAMANOS), (self.fecha, FECHAS)):
            ttk.Combobox(izq, textvariable=var, values=list(opciones),
                         state="readonly").pack(fill="x", pady=(8, 0))
        self.ocultos = tk.BooleanVar()
        ttk.Checkbutton(izq, text="Incluir ocultos",
                        variable=self.ocultos).pack(anchor="w", pady=8)

        der = ttk.Frame(self.root, padding=(0, 10, 10, 10))
        der.pack(side="left", fill="both", expand=True)
        barra = ttk.Frame(der)
        barra.pack(fill="x")
        self.consulta = tk.StringVar()
        self.entrada = ttk.Entry(barra, textvariable=self.consulta, font=("Sans", 13))
        self.entrada.pack(side="left", fill="x", expand=True)
        self.entrada.focus()
        self.boton = ttk.Button(barra, text="Buscar", command=self.alternar)
        self.boton.pack(side="left", padx=(6, 0))

        self.estado = tk.StringVar(
            value="Escribe un nombre (o *.pdf) y pulsa Enter. Doble clic abre.")
        ttk.Label(der, textvariable=self.estado).pack(anchor="w", pady=6)

        marco = ttk.Frame(der)
        marco.pack(fill="both", expand=True)
        self.tabla = ttk.Treeview(marco, columns=[c[0] for c in self.COLUMNAS],
                                  show="headings")
        for clave, titulo, ancho in self.COLUMNAS:
            self.tabla.heading(clave, text=titulo,
                               command=lambda c=clave: self.ordenar(c))
            self.tabla.column(clave, width=ancho,
                              anchor="e" if clave == "tamano" else "w")
        barra_y = ttk.Scrollbar(marco, command=self.tabla.yview)
        self.tabla.configure(yscrollcommand=barra_y.set)
        self.tabla.pack(side="left", fill="both", expand=True)
        barra_y.pack(side="left", fill="y")

        self.menu = tk.Menu(self.root, tearoff=False)
        self.menu.add_command(label="Abrir", command=self.abrir)
        self.menu.add_command(label="Abrir su carpeta", command=self.abrir_carpeta)
        self.menu.add_command(label="Copiar ruta", command=self.copiar)
        self.tabla.bind("<Double-1>", self.doble_clic)
        self.tabla.bind("<Return>", lambda e: self.abrir())
        self.tabla.bind("<Button-3>", self.mostrar_menu)
        self.tabla.bind("<Control-c>", lambda e: self.copiar())
        self.entrada.bind("<Return>", lambda e: self.iniciar())
        self.root.bind("<Escape>", lambda e: self.detener())

    def _agregar_carpeta(self, nombre, ruta):
        if ruta in self.carpetas:
            self.carpetas[ruta].set(True)
            return
        self.carpetas[ruta] = var = tk.BooleanVar(value=True)
        ttk.Checkbutton(self.marco_carpetas, text=nombre, variable=var).pack(anchor="w")

    def elegir_carpeta(self):
        ruta = filedialog.askdirectory(initialdir=HOME)
        if ruta:
            self._agregar_carpeta(os.path.basename(ruta) or ruta, ruta)

    # --- búsqueda en segundo plano ---
    def alternar(self):
        self.detener() if self.cancelar else self.iniciar()

    def detener(self):
        if not self.cancelar:
            return
        cancelar, cola, inicio, fallos = self.en_curso
        cancelar.set()
        while True:  # recoge lo que ya había encontrado
            try:
                a = cola.get_nowait()
            except queue.Empty:
                self.terminar(inicio, fallos, detenida=True)
                return
            if a is None:  # en realidad ya había terminado
                self.terminar(inicio, fallos, detenida=fallos["cortada"])
                return
            self.resultados.append(a)

    def iniciar(self):
        carpetas = [r for r, v in self.carpetas.items() if v.get()]
        if not carpetas:
            messagebox.showwarning("Pesca", "Selecciona al menos una carpeta.")
            return
        extensiones = [x for n, v in self.categorias.items() if v.get()
                       for x in CATEGORIAS[n].split()]
        extensiones += self.extra.get().replace(",", " ").replace("*", "").split()
        filtros = dict(extensiones=extensiones, consulta=self.consulta.get(),
                       tamano_min=TAMANOS[self.tamano.get()],
                       dias=FECHAS[self.fecha.get()], ocultos=self.ocultos.get())
        if self.cancelar:
            self.cancelar.set()  # la búsqueda anterior queda descartada
        self.resultados = []
        self.pintar()
        self.cancelar = cancelar = threading.Event()
        cola = queue.Queue()
        self.boton.config(text="Detener")
        self.estado.set("Buscando…")
        inicio = time.monotonic()

        fallos = {"rutas": 0, "primera": "", "fatal": "", "cortada": False}
        self.en_curso = (cancelar, cola, inicio, fallos)

        def anotar(ruta, error):
            fallos["primera"] = fallos["primera"] or ruta
            fallos["rutas"] += 1

        def trabajar():  # nunca toca la interfaz: solo la cola
            try:
                for a in buscar(carpetas, cancelar=cancelar, al_fallar=anotar,
                                **filtros):
                    cola.put(a)
            except Exception as error:
                fallos["fatal"] = f"{type(error).__name__}: {error}"
            finally:
                fallos["cortada"] = cancelar.is_set()
                cola.put(None)  # fallos se lee solo después de recibir esto

        threading.Thread(target=trabajar, daemon=True).start()
        self.root.after(50, self.recibir, cola, cancelar, inicio, fallos)

    def recibir(self, cola, cancelar, inicio, fallos):
        if cancelar is not self.cancelar:
            return  # búsqueda reemplazada por otra más nueva
        fin = False
        limite = time.monotonic() + 0.03
        while time.monotonic() < limite:
            try:
                a = cola.get_nowait()
            except queue.Empty:
                break
            if a is None:
                fin = True
                break
            self.resultados.append(a)
        if not fin:
            self.estado.set(f"Buscando… {len(self.resultados)} encontrados")
            self.root.after(50, self.recibir, cola, cancelar, inicio, fallos)
            return
        self.terminar(inicio, fallos, detenida=fallos["cortada"])

    def terminar(self, inicio, fallos, detenida):
        self.cancelar = None
        self.boton.config(text="Buscar")
        self.pintar()
        total = sum(a.tamano for a in self.resultados)
        texto = (f"{len(self.resultados)} archivos · {tamano_legible(total)} · "
                 f"{time.monotonic() - inicio:.1f} s")
        if detenida:
            texto += " · detenida"
        if len(self.resultados) > MAX_FILAS:
            texto += f" · se muestran {MAX_FILAS}"
        # los avisos van delante para que no queden cortados
        if fallos["rutas"]:
            primera = fallos["primera"].replace(HOME, "~", 1)
            texto = (f"INCOMPLETA: {fallos['rutas']} sin leer (p. ej. {primera})"
                     f" · {texto}")
        if fallos["fatal"]:
            texto = f"LA BÚSQUEDA FALLÓ ({fallos['fatal']}) · {texto}"
        self.estado.set(texto.encode("utf-8", "replace").decode())

    # --- tabla y acciones ---
    def ordenar(self, columna):
        anterior, inverso = self.orden
        self.orden = (columna, not inverso if columna == anterior else False)
        self.pintar()

    def pintar(self):
        columna, inverso = self.orden
        claves = {"nombre": lambda a: a.nombre.casefold(),
                  "carpeta": lambda a: os.path.dirname(a.ruta).casefold(),
                  "tamano": lambda a: a.tamano, "fecha": lambda a: a.fecha}
        elegido = self.seleccionado()
        self.resultados.sort(key=claves[columna], reverse=inverso)
        self.tabla.delete(*self.tabla.get_children())
        self.filas = {}
        for a in self.resultados[:MAX_FILAS]:
            fila = self.tabla.insert("", "end", values=(
                a.nombre, os.path.dirname(a.ruta).replace(HOME, "~", 1),
                tamano_legible(a.tamano),
                fecha_legible(a.fecha)))
            self.filas[fila] = a
            if elegido and a.ruta == elegido.ruta:
                self.tabla.selection_set(fila)
                self.tabla.focus(fila)
                self.tabla.see(fila)

    def seleccionado(self):
        sel = self.tabla.selection()
        return self.filas.get(sel[0]) if sel else None

    def doble_clic(self, evento):
        if self.tabla.identify_region(evento.x, evento.y) == "cell":
            self.abrir()

    def mostrar_menu(self, evento):
        fila = self.tabla.identify_row(evento.y)
        if fila:
            self.tabla.selection_set(fila)
            self.menu.tk_popup(evento.x_root, evento.y_root)

    def _xdg_open(self, ruta):
        if not os.path.exists(ruta):
            messagebox.showerror("Pesca", self._visible(f"Ya no existe:\n{ruta}"))
            return
        try:
            proceso = subprocess.Popen(["xdg-open", ruta])
        except OSError as error:
            messagebox.showerror("Pesca", f"No se pudo abrir: {error}")
            return
        self.root.after(500, self._revisar, proceso, ruta)

    def _revisar(self, proceso, ruta):
        codigo = proceso.poll()  # también libera el proceso terminado
        if codigo is None:
            self.root.after(500, self._revisar, proceso, ruta)
        elif codigo:
            messagebox.showerror(
                "Pesca", self._visible(f"No se pudo abrir (código {codigo}):\n{ruta}"))

    @staticmethod
    def _visible(texto):
        return texto.encode("utf-8", "replace").decode()

    def abrir(self):
        a = self.seleccionado()
        if a:
            self._xdg_open(a.ruta)

    def abrir_carpeta(self):
        a = self.seleccionado()
        if a:
            self._xdg_open(os.path.dirname(a.ruta))

    def copiar(self):
        a = self.seleccionado()
        if a:
            self.root.clipboard_clear()
            self.root.clipboard_append(a.ruta)


if __name__ == "__main__":
    ventana = tk.Tk()
    Pesca(ventana)
    ventana.mainloop()
