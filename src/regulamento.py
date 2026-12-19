"""Consulta sob demanda ao Regulamento Interno por capítulo (Garantia 4).

Em vez de carregar `dados/regulamento.md` nas instruções do agente ou despejar
o documento inteiro no histórico da sessão, o arquivo é indexado por capítulo
e exposto em duas etapas: listagem do sumário e leitura apenas do capítulo
relevante à dúvida do morador.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from typing import Any

from . import config

_CAPITULO_RE = re.compile(r"^##\s+Capítulo\s+([IVXLCDM]+):\s*(.+)$", re.MULTILINE)

_ARABICO_PARA_ROMANO: dict[str, str] = {
    "1": "I",
    "2": "II",
    "3": "III",
    "4": "IV",
    "5": "V",
    "6": "VI",
    "7": "VII",
    "8": "VIII",
    "9": "IX",
    "10": "X",
    "11": "XI",
    "12": "XII",
    "13": "XIII",
    "14": "XIV",
}


def _normalizar_texto(texto: str) -> str:
    nfkd = unicodedata.normalize("NFKD", texto.strip().lower())
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


@functools.lru_cache(maxsize=1)
def _indexar_capitulos() -> dict[str, dict[str, str]]:
    caminho = config.DADOS_DIR / "regulamento.md"
    texto = caminho.read_text(encoding="utf-8")
    matches = list(_CAPITULO_RE.finditer(texto))
    capitulos: dict[str, dict[str, str]] = {}

    for idx, match in enumerate(matches):
        numero = match.group(1).strip().upper()
        titulo = match.group(2).strip()
        inicio = match.start()
        fim = matches[idx + 1].start() if idx + 1 < len(matches) else len(texto)
        conteudo = texto[inicio:fim].strip()
        capitulos[numero] = {
            "capitulo": numero,
            "titulo": titulo,
            "conteudo": conteudo,
        }

    return capitulos


def listar_capitulos_regulamento() -> dict[str, Any]:
    """Retorna apenas o sumário (número romano e título) dos capítulos do regulamento interno."""
    capitulos = _indexar_capitulos()
    return {
        "capitulos": [
            {"capitulo": cap["capitulo"], "titulo": cap["titulo"]}
            for cap in capitulos.values()
        ]
    }


def ler_capitulo_regulamento(capitulo: str) -> dict[str, Any]:
    """Lê exclusivamente o texto de um único capítulo do regulamento interno.

    Args:
        capitulo: Número romano (ex: 'IV'), número arábico (ex: '4') ou termo
            do título do capítulo (ex: 'Piscina').
    """
    capitulos = _indexar_capitulos()
    consulta = capitulo.strip()
    chave_upper = consulta.upper()

    if chave_upper in capitulos:
        return capitulos[chave_upper]

    if consulta in _ARABICO_PARA_ROMANO:
        romano = _ARABICO_PARA_ROMANO[consulta]
        if romano in capitulos:
            return capitulos[romano]

    consulta_norm = _normalizar_texto(consulta)
    for cap in capitulos.values():
        titulo_norm = _normalizar_texto(cap["titulo"])
        if consulta_norm and (consulta_norm in titulo_norm or titulo_norm in consulta_norm):
            return cap

    return {
        "erro": f"Capítulo '{capitulo}' não encontrado. Use `listar_capitulos_regulamento` para ver os capítulos disponíveis."
    }
