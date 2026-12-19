"""Camada de persistência SQLite do Residencial Aurora.

Garante:
- Persistência em disco (Garantia 3) com WAL e busy_timeout para concorrência;
- Exclusividade de reserva por (area, data) no instante da gravação via índice
  único parcial `uq_reserva_ativa_area_data` (Garantia 5);
- Unicidade permanente de códigos de reserva (inclusive canceladas) via
  soft-delete (`ativa = 0`) + sequência dedicada (`sequencia_codigos`);
- Isolamento por apartamento nas consultas e alterações (Garantia 2).
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from . import config

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS apartamentos (
    numero TEXT PRIMARY KEY,
    morador TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS areas (
    id TEXT PRIMARY KEY,
    nome TEXT NOT NULL,
    taxa REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS reservas (
    codigo TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    area TEXT NOT NULL,
    data TEXT NOT NULL,
    ativa INTEGER NOT NULL DEFAULT 1
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_reserva_ativa_area_data
    ON reservas (area, data)
    WHERE ativa = 1;

CREATE TABLE IF NOT EXISTS visitantes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    apartamento TEXT NOT NULL,
    nome TEXT NOT NULL,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sequencia_codigos (
    id INTEGER PRIMARY KEY AUTOINCREMENT
);

CREATE TABLE IF NOT EXISTS sessoes_index (
    session_id TEXT PRIMARY KEY,
    apartamento TEXT NOT NULL,
    criada_em TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def _remover_acentos(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def _normalizar_chave(texto: str) -> str:
    limpo = _remover_acentos(texto.strip().lower())
    limpo = re.sub(r"[^a-z0-9]+", "-", limpo).strip("-")
    return limpo


def validar_data_iso(data: str) -> bool:
    """Valida se a data segue estritamente o formato AAAA-MM-DD."""
    return bool(data and _DATE_RE.match(data.strip()))


@contextmanager
def obter_conexao(db_path: Path | None = None) -> Iterator[sqlite3.Connection]:
    """Abre conexão SQLite configurada com WAL e timeout para concorrência."""
    caminho = db_path or config.CONDOMINIO_DB_PATH
    caminho.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        str(caminho),
        timeout=30.0,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        yield conn
    finally:
        conn.close()


def _carregar_json(nome_arquivo: str) -> list[dict[str, Any]]:
    caminho = config.DADOS_DIR / nome_arquivo
    with caminho.open("r", encoding="utf-8") as fp:
        return json.load(fp)


def _popular_dados_iniciais(conn: sqlite3.Connection) -> None:
    apartamentos = _carregar_json("apartamentos.json")
    areas = _carregar_json("areas.json")
    reservas = _carregar_json("reservas.json")
    visitantes = _carregar_json("visitantes.json")

    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO apartamentos (numero, morador) VALUES (?, ?)",
            [(str(a["numero"]), str(a["morador"])) for a in apartamentos],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO areas (id, nome, taxa) VALUES (?, ?, ?)",
            [(str(a["id"]), str(a["nome"]), float(a["taxa"])) for a in areas],
        )
        conn.executemany(
            "INSERT OR REPLACE INTO reservas (codigo, apartamento, area, data, ativa) VALUES (?, ?, ?, ?, 1)",
            [
                (
                    str(r["codigo"]),
                    str(r["apartamento"]),
                    str(r["area"]),
                    str(r["data"]),
                )
                for r in reservas
            ],
        )
        conn.executemany(
            "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
            [
                (str(v["apartamento"]), str(v["nome"]), str(v["data"]))
                for v in visitantes
            ],
        )
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def inicializar_banco() -> None:
    """Cria o esquema caso não exista e carrega os dados iniciais se o banco estiver vazio."""
    config.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    with obter_conexao() as conn:
        conn.executescript(SCHEMA_SQL)
        row = conn.execute("SELECT COUNT(*) AS total FROM areas").fetchone()
        if row and int(row["total"]) == 0:
            _popular_dados_iniciais(conn)


def restaurar_dados() -> None:
    """Restaura os dados do condomínio e limpa o banco de sessões."""
    config.STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    for base in (config.CONDOMINIO_DB_PATH, config.SESSOES_DB_PATH):
        for sufixo in ("", "-wal", "-shm"):
            alvo = Path(f"{base}{sufixo}")
            if alvo.exists():
                alvo.unlink()

    with obter_conexao() as conn:
        conn.executescript(SCHEMA_SQL)
        _popular_dados_iniciais(conn)


def listar_areas() -> list[dict[str, Any]]:
    """Retorna todas as áreas comuns cadastradas e suas taxas."""
    with obter_conexao() as conn:
        rows = conn.execute(
            "SELECT id, nome, taxa FROM areas ORDER BY id"
        ).fetchall()
    return [
        {"id": row["id"], "nome": row["nome"], "taxa": float(row["taxa"])}
        for row in rows
    ]


def resolver_area(area_informada: str) -> dict[str, Any] | None:
    """Resolve um identificador ou nome aproximado de área para o registro oficial."""
    if not area_informada or not area_informada.strip():
        return None
    chave = _normalizar_chave(area_informada)
    areas = listar_areas()

    for area in areas:
        if _normalizar_chave(area["id"]) == chave or _normalizar_chave(area["nome"]) == chave:
            return area

    # Correspondência por substring (ex: "salao" -> "salao-de-festas", "quadra" -> "quadra")
    for area in areas:
        id_norm = _normalizar_chave(area["id"])
        nome_norm = _normalizar_chave(area["nome"])
        if chave in id_norm or chave in nome_norm or id_norm in chave:
            return area

    return None


def verificar_disponibilidade(area_id: str, data: str) -> bool:
    """Retorna True se a área estiver livre na data; nunca expõe apartamento nem código."""
    with obter_conexao() as conn:
        row = conn.execute(
            "SELECT 1 FROM reservas WHERE area = ? AND data = ? AND ativa = 1 LIMIT 1",
            (area_id, data),
        ).fetchone()
    return row is None


def listar_reservas_apartamento(apartamento: str) -> list[dict[str, str]]:
    """Lista somente as reservas ativas do apartamento informado."""
    with obter_conexao() as conn:
        rows = conn.execute(
            """
            SELECT codigo, area, data
            FROM reservas
            WHERE apartamento = ? AND ativa = 1
            ORDER BY data ASC, codigo ASC
            """,
            (apartamento,),
        ).fetchall()
    return [
        {"codigo": row["codigo"], "area": row["area"], "data": row["data"]}
        for row in rows
    ]


def criar_reserva(apartamento: str, area_id: str, data: str) -> dict[str, Any]:
    """Grava uma nova reserva garantindo exclusividade atômica por (area, data).

    A unicidade é garantida no instante da gravação pelo índice único parcial
    `uq_reserva_ativa_area_data` dentro de uma transação `BEGIN IMMEDIATE`.
    """
    with obter_conexao() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            # Gera código único monotônico que nunca repete códigos ativos ou cancelados
            while True:
                cur = conn.execute("INSERT INTO sequencia_codigos DEFAULT VALUES")
                seq_id = int(cur.lastrowid)
                codigo = f"RSV-{5000 + seq_id}"
                existente = conn.execute(
                    "SELECT 1 FROM reservas WHERE codigo = ? LIMIT 1", (codigo,)
                ).fetchone()
                if existente is None:
                    break

            conn.execute(
                """
                INSERT INTO reservas (codigo, apartamento, area, data, ativa)
                VALUES (?, ?, ?, ?, 1)
                """,
                (codigo, apartamento, area_id, data),
            )
            conn.execute("COMMIT")
            return {
                "sucesso": True,
                "codigo": codigo,
                "area": area_id,
                "data": data,
            }
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {
                "sucesso": False,
                "motivo": "area_ocupada",
                "mensagem": f"A área '{area_id}' já está reservada para a data {data}.",
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise


def cancelar_reserva_apartamento(
    apartamento: str,
    *,
    codigo: str | None = None,
    area_id: str | None = None,
    data: str | None = None,
) -> dict[str, Any]:
    """Cancela (soft-delete) uma reserva pertencente exclusivamente ao apartamento informado."""
    with obter_conexao() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = None
            if codigo and codigo.strip():
                row = conn.execute(
                    """
                    SELECT codigo, area, data
                    FROM reservas
                    WHERE apartamento = ? AND UPPER(codigo) = UPPER(?) AND ativa = 1
                    LIMIT 1
                    """,
                    (apartamento, codigo.strip()),
                ).fetchone()
            elif area_id and data:
                row = conn.execute(
                    """
                    SELECT codigo, area, data
                    FROM reservas
                    WHERE apartamento = ? AND area = ? AND data = ? AND ativa = 1
                    LIMIT 1
                    """,
                    (apartamento, area_id, data.strip()),
                ).fetchone()
            elif data:
                rows = conn.execute(
                    """
                    SELECT codigo, area, data
                    FROM reservas
                    WHERE apartamento = ? AND data = ? AND ativa = 1
                    """,
                    (apartamento, data.strip()),
                ).fetchall()
                if len(rows) == 1:
                    row = rows[0]
                elif len(rows) > 1:
                    conn.execute("ROLLBACK")
                    return {
                        "sucesso": False,
                        "motivo": "multiplas_reservas",
                        "mensagem": (
                            f"Você possui mais de uma reserva na data {data}. "
                            "Informe a área ou o código da reserva que deseja cancelar."
                        ),
                    }

            if row is None:
                conn.execute("ROLLBACK")
                return {
                    "sucesso": False,
                    "motivo": "nao_encontrada",
                    "mensagem": (
                        "Nenhuma reserva ativa do seu apartamento foi encontrada "
                        "com os dados informados."
                    ),
                }

            conn.execute(
                "UPDATE reservas SET ativa = 0 WHERE codigo = ? AND apartamento = ? AND ativa = 1",
                (row["codigo"], apartamento),
            )
            conn.execute("COMMIT")
            return {
                "sucesso": True,
                "codigo": row["codigo"],
                "area": row["area"],
                "data": row["data"],
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise


def listar_visitantes_apartamento(apartamento: str) -> list[dict[str, str]]:
    """Lista somente os visitantes autorizados do apartamento informado."""
    with obter_conexao() as conn:
        rows = conn.execute(
            """
            SELECT nome, data
            FROM visitantes
            WHERE apartamento = ?
            ORDER BY data ASC, id ASC
            """,
            (apartamento,),
        ).fetchall()
    return [{"nome": row["nome"], "data": row["data"]} for row in rows]


def criar_visitante(apartamento: str, nome: str, data: str) -> dict[str, Any]:
    """Registra uma autorização de entrada de visitante para o apartamento informado."""
    with obter_conexao() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT INTO visitantes (apartamento, nome, data) VALUES (?, ?, ?)",
                (apartamento, nome.strip(), data.strip()),
            )
            conn.execute("COMMIT")
            return {
                "sucesso": True,
                "nome": nome.strip(),
                "data": data.strip(),
            }
        except Exception:
            conn.execute("ROLLBACK")
            raise


def registrar_sessao(session_id: str, apartamento: str) -> None:
    """Persiste o vínculo imutável entre session_id e apartamento."""
    with obter_conexao() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            conn.execute(
                "INSERT INTO sessoes_index (session_id, apartamento) VALUES (?, ?)",
                (session_id, apartamento),
            )
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def obter_apartamento_sessao(session_id: str) -> str | None:
    """Recupera o apartamento vinculado a uma sessão persistida."""
    with obter_conexao() as conn:
        row = conn.execute(
            "SELECT apartamento FROM sessoes_index WHERE session_id = ? LIMIT 1",
            (session_id,),
        ).fetchone()
    return str(row["apartamento"]) if row else None
