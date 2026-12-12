"""Invitados del piloto: quién puede entrar a la web.

Uso:
    python -m scripts.invitar                       # lista los invitados
    python -m scripts.invitar ana@pyme.cl           # invita
    python -m scripts.invitar --quitar ana@pyme.cl  # retira y cierra sus sesiones

Usa ``DATABASE_URL`` (Supabase) si está definida; si no, ``state.db``.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from mapache.config import load_dotenv
from mapache.cuentas import invitar, listar_invitados, quitar_invitado
from mapache.store import connect


def main(argv: list[str] | None = None) -> int:
    """Lista, invita o retira un correo."""
    parser = argparse.ArgumentParser(description="Invitados del piloto de Mapache")
    parser.add_argument("correo", nargs="?")
    parser.add_argument("--quitar", action="store_true", help="retira la invitación")
    args = parser.parse_args(argv)
    if args.quitar and not args.correo:
        parser.error("--quitar necesita un correo")
    if args.correo and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", args.correo):
        print("Error: correo no válido.", file=sys.stderr)
        return 1

    load_dotenv()
    url = os.environ.get("DATABASE_URL", "").strip()
    with closing(connect(url, Path("state.db"))) as conn:
        if not args.correo:
            print("\n".join(listar_invitados(conn)))
        elif args.quitar:
            existia = quitar_invitado(conn, args.correo)
            print("Invitación retirada." if existia else "No estaba invitado.")
        else:
            invitar(conn, args.correo, datetime.now(UTC).isoformat())
            print("Invitación registrada.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
