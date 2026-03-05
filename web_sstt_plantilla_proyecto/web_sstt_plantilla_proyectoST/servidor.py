# coding=utf-8
#!/usr/bin/env python3

import socket
import selectors    #https://docs.python.org/3/library/selectors.html
import select
import types        # Para definir el tipo de datos data
import argparse     # Leer parametros de ejecución
import os           # Obtener ruta y extension
from datetime import datetime, timedelta, timezone # Fechas de los mensajes HTTP
import time         # Timeout conexión
import sys          # sys.exit
import re           # Analizador sintáctico
import logging      # Para imprimir logs
import threading    # Para concurrencia en Windows


BUFSIZE = 8192 # Tamaño máximo del buffer que se puede utilizar
TIMEOUT_CONNECTION = 20 # Timout para la conexión persistente
MAX_ACCESOS = 10

# Extensiones admitidas (extension, name in HTTP)
filetypes = {"gif":"image/gif", "jpg":"image/jpg", "jpeg":"image/jpeg", "png":"image/png",
             "htm":"text/htm", "html":"text/html", "css":"text/css", "js":"text/js"}

# Configuración de logging
logging.basicConfig(level=logging.INFO,
                    format='[%(asctime)s.%(msecs)03d] [%(levelname)-7s] %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger()


def enviar_mensaje(cs, data):
    """ Esta función envía datos (data) a través del socket cs
        Devuelve el número de bytes enviados.
    """
    total_bytes = 0
    longitud = len(data)
    while total_bytes < longitud:
        enviados = cs.send(data[total_bytes:])
        if enviados == 0:
            raise RuntimeError("Conexión rota")
        total_bytes += enviados
    return total_bytes


def recibir_mensaje(cs):
    """ Esta función recibe datos a través del socket cs
        Leemos la información que nos llega. recv() devuelve un string con los datos.
    """
    buffer = b""
    data = cs.recv(BUFSIZE)
    while data:
        buffer += data
        if len(data) < BUFSIZE:
            break
        data = cs.recv(BUFSIZE)
    return buffer


def cerrar_conexion(cs):
    """ Esta función cierra una conexión activa.
    """
    cs.close()


def process_cookies(headers, cs):
    """ Esta función procesa la cookie cookie_counter
        1. Se analizan las cabeceras en headers para buscar la cabecera Cookie
        2. Una vez encontrada una cabecera Cookie se comprueba si el valor es cookie_counter
        3. Si no se encuentra cookie_counter , se devuelve 1
        4. Si se encuentra y tiene el valor MAX_ACCESSOS se devuelve MAX_ACCESOS
        5. Si se encuentra y tiene un valor 1 <= x < MAX_ACCESOS se incrementa en 1 y se devuelve el valor
    """
    contador = None
    for header in headers:
        if header.startswith("Cookie: "):
            if "cookie_counter=" in header:
                parte = header.split("cookie_counter=")[1]
                numero = parte.split(";")[0]
                contador = int(numero)
    if contador is None:
        return 1
    if contador >= MAX_ACCESOS:
        return MAX_ACCESOS
    return contador + 1


def enviar_error_html(cs, codigo, mensaje):
    """Envía error HTTP con pequeña página HTML"""
    cuerpo = f"<html><body><h1>{codigo} {mensaje}</h1></body></html>"
    response = f"HTTP/1.1 {codigo} {mensaje}\r\nContent-Type: text/html\r\nContent-Length: {len(cuerpo)}\r\nConnection: close\r\n\r\n{cuerpo}"
    enviar_mensaje(cs, response.encode())


def process_web_request(cs, webroot):
    """ Procesamiento principal de los mensajes recibidos.
        Típicamente se seguirá un procedimiento similar al siguiente (aunque el alumno puede modificarlo si lo desea)

        * Bucle para esperar hasta que lleguen datos en la red a través del socket cs con select()

            * Se comprueba si hay que cerrar la conexión por exceder TIMEOUT_CONNECTION segundos
              sin recibir ningún mensaje o hay datos. Se utiliza select.select

            * Si no es por timeout y hay datos en el socket cs.
                * Leer los datos con recv.
                * Analizar que la línea de solicitud y comprobar está bien formateada según HTTP 1.1
                    * Devuelve una lista con los atributos de las cabeceras.
                    * Comprobar si la versión de HTTP es 1.1
                    * Comprobar si es un método GET o POST. Si no devolver un error Error 405 "Method Not Allowed".
                    * Leer URL y eliminar parámetros si los hubiera
                    * Comprobar si el recurso solicitado es /, En ese caso el recurso es index.html
                    * Construir la ruta absoluta del recurso (webroot + recurso solicitado)
                    * Comprobar que el recurso (fichero) existe, si no devolver Error 404 "Not found"
                    * Analizar las cabeceras. Imprimir cada cabecera y su valor. Si la cabecera es Cookie comprobar
                      el valor de cookie_counter para ver si ha llegado a MAX_ACCESOS.
                      Si se ha llegado a MAX_ACCESOS devolver un Error "403 Forbidden"
                    * Obtener el tamaño del recurso en bytes.
                    * Extraer extensión para obtener el tipo de archivo. Necesario para la cabecera Content-Type
                    * Preparar respuesta con código 200. Construir una respuesta que incluya: la línea de respuesta y
                      las cabeceras Date, Server, Connection, Set-Cookie (para la cookie cookie_counter),
                      Content-Length y Content-Type.
                    * Leer y enviar el contenido del fichero a retornar en el cuerpo de la respuesta.
                    * Se abre el fichero en modo lectura y modo binario
                        * Se lee el fichero en bloques de BUFSIZE bytes (8KB)
                        * Cuando ya no hay más información para leer, se corta el bucle

            * Si es por timeout, se cierra el socket tras el período de persistencia.
                * NOTA: Si hay algún error, enviar una respuesta de error con una pequeña página HTML que informe del error.
    """
    start_time = time.time()
    try:
        ready_sockets, _, _ = select.select([cs], [], [], TIMEOUT_CONNECTION)
        if not ready_sockets:
            logger.info("Timeout alcanzado, cerrando conexión")
            cerrar_conexion(cs)
            return

        request_data = recibir_mensaje(cs)
        if not request_data:
            logger.info("Cliente cerró la conexión")
            cerrar_conexion(cs)
            return

        try:
            request_text = request_data.decode("utf-8")
        except UnicodeDecodeError:
            request_text = request_data.decode("latin1")

        lines = request_text.split("\r\n")
        request_line = lines[0]
        headers = lines[1:]

        logger.debug(f"Línea de solicitud: {request_line}")
        for header in headers:
            if header:
                logger.debug(f"Cabecera: {header}")

        match = re.match(r"^(GET|POST) (\S+) HTTP/1\.1$", request_line)
        if not match:
            enviar_error_html(cs, 400, "Bad Request")
            cerrar_conexion(cs)
            return

        method, url = match.groups()
        if method not in ("GET", "POST"):
            enviar_error_html(cs, 405, "Method Not Allowed")
            cerrar_conexion(cs)
            return

        url = url.split("?")[0]
        if url == "/":
            url = "/index.html"

        filepath = os.path.join(webroot, url.lstrip("/"))
        if not os.path.exists(filepath):
            enviar_error_html(cs, 404, "Not Found")
            cerrar_conexion(cs)
            return

        cookie_counter = process_cookies(headers, cs)
        if cookie_counter >= MAX_ACCESOS:
            enviar_error_html(cs, 403, "Forbidden")
            cerrar_conexion(cs)
            return

        filesize = os.path.getsize(filepath)
        ext = filepath.split(".")[-1].lower()
        content_type = filetypes.get(ext, "application/octet-stream")

        now = datetime.now(timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        response_headers = [
            "HTTP/1.1 200 OK",
            f"Date: {now}",
            "Server: PythonHTTPServer/1.0",
            "Connection: close",
            f"Set-Cookie: cookie_counter={cookie_counter}; Path=/",
            f"Content-Length: {filesize}",
            f"Content-Type: {content_type}",
            "\r\n"
        ]

        enviar_mensaje(cs, "\r\n".join(response_headers).encode())

        with open(filepath, "rb") as f:
            while True:
                data = f.read(BUFSIZE)
                if not data:
                    break
                enviar_mensaje(cs, data)

        cerrar_conexion(cs)

    except Exception as e:
        logger.error(f"Error procesando la solicitud: {e}")
        try:
            enviar_error_html(cs, 500, "Internal Server Error")
        except:
            pass
        cerrar_conexion(cs)


def main():
    """ Función principal del servidor
    """

    try:

        # Argument parser para obtener la ip y puerto de los parámetros de ejecución del programa. IP por defecto 0.0.0.0
        parser = argparse.ArgumentParser()
        parser.add_argument("-p", "--port", help="Puerto del servidor", type=int, required=True)
        parser.add_argument("-ip", "--host", help="Dirección IP del servidor o localhost", required=True)
        parser.add_argument("-wb", "--webroot", help="Directorio base desde donde se sirven los ficheros (p.ej. /home/user/mi_web)")
        parser.add_argument('--verbose', '-v', action='store_true', help='Incluir mensajes de depuración en la salida')
        args = parser.parse_args()

        if args.verbose:
            logger.setLevel(logging.DEBUG)

        logger.info('Enabling server in address {} and port {}.'.format(args.host, args.port))
        logger.info("Serving files from {}".format(args.webroot))

        """ Funcionalidad a realizar
        * Crea un socket TCP (SOCK_STREAM)
        * Permite reusar la misma dirección previamente vinculada a otro proceso. Debe ir antes de sock.bind
        * Vinculamos el socket a una IP y puerto elegidos

        * Escucha conexiones entrantes
        logger.info("Esperando conexiones...")

        * Bucle infinito para mantener el servidor activo indefinidamente
            - Aceptamos la conexión

            - Creamos un proceso hijo (en Windows usamos threads)

            - Si es el proceso hijo se cierra el socket del padre y procesar la petición con process_web_request()

            - Si es el proceso padre cerrar el socket que gestiona el hijo.
        """

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((args.host, args.port))
        sock.listen(5)
        logger.info("Esperando conexiones...")

        while True:
            try:
                cs, addr = sock.accept()
                logger.info(f"Conexión aceptada de {addr}")
                hilo = threading.Thread(target=process_web_request, args=(cs, args.webroot))
                hilo.start()
            except KeyboardInterrupt:
                True

    except KeyboardInterrupt:
        True


if __name__== "__main__":
    main()
