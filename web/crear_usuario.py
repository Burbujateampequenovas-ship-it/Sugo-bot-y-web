"""
Crea un usuario del panel o le cambia la contraseña.
No hay registro desde la web: los usuarios solo se crean con este comando.

Lo más fácil: doble clic en web/cambiar_clave.bat

O desde la carpeta del proyecto:
    python web/crear_usuario.py nombre

Guarda el usuario en dos archivos de tu PC (ninguno se sube a GitHub):
  • usuarios.produccion.local.json -> lo que va en la variable ADMIN_USUARIOS de Railway
  • usuarios.local.json            -> para probar el panel en tu PC

Para sacar a alguien: borralo de usuarios.produccion.local.json y volvé a cargar ADMIN_USUARIOS.
"""
import getpass
import json
import sys
from pathlib import Path

from werkzeug.security import generate_password_hash

CARPETA = Path(__file__).resolve().parent
PRODUCCION = CARPETA / "usuarios.produccion.local.json"
LOCAL = CARPETA / "usuarios.local.json"


def guardar(archivo: Path, usuario: str, cifrada: str) -> dict:
    usuarios = json.loads(archivo.read_text(encoding="utf-8")) if archivo.exists() else {}
    usuarios[usuario] = cifrada
    archivo.write_text(json.dumps(usuarios, indent=2), encoding="utf-8")
    return usuarios


def main() -> None:
    argumentos = [a for a in sys.argv[1:] if not a.startswith("--")]
    usuario = (argumentos[0] if argumentos else input("Usuario (ej. luciano): ")).strip().lower()
    if not usuario:
        sys.exit("Escribí un nombre de usuario.")

    clave = getpass.getpass(f"Contraseña nueva para «{usuario}» (no se ve mientras escribís): ")
    if not clave:
        sys.exit("Escribí una contraseña.")
    if getpass.getpass("Repetila: ") != clave:
        sys.exit("No coinciden. No se cambió nada.")

    cifrada = generate_password_hash(clave)
    nuevo = usuario not in (json.loads(PRODUCCION.read_text(encoding="utf-8")) if PRODUCCION.exists() else {})
    usuarios = guardar(PRODUCCION, usuario, cifrada)
    guardar(LOCAL, usuario, cifrada)
    print(f"\n✅ Usuario «{usuario}» {'creado' if nuevo else 'con contraseña nueva'}.")
    print("\nÚltimo paso: copiá TODA la línea de abajo y pegásela a Claude en el chat")
    print("(o cargala vos en Railway → servicio web → Variables → ADMIN_USUARIOS).")
    print("No es tu contraseña: es una versión cifrada que no se puede revertir.\n")
    print(json.dumps(usuarios, separators=(",", ":")))


if __name__ == "__main__":
    main()
