"""Script CLI para restaurar os dados iniciais do Residencial Aurora."""

from __future__ import annotations

from . import database


def main() -> None:
    database.restaurar_dados()
    print("Dados do Residencial Aurora restaurados com sucesso.")


if __name__ == "__main__":
    main()
