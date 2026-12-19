"""Tools ADK de reservas e visitantes com garantias implementadas em código.

- Garantia 1: `reservar_area` exige confirmação via `require_confirmation=requer_confirmacao_reserva`
  quando a área tem taxa > 0; `autorizar_visitante` exige `require_confirmation=True`.
  Ambas também validam `tool_context.tool_confirmation.confirmed` como defesa em profundidade.
- Garantia 2: nenhuma tool aceita `apartamento` como parâmetro do modelo; todas
  leem o apartamento exclusivamente de `tool_context.state["apartamento"]`.
- Garantia 5: `reservar_area` delega a escrita para `database.criar_reserva`,
  que impõe exclusividade atômica por `(area, data)` no SQLite.
"""

from __future__ import annotations

from typing import Any

from google.adk.tools import FunctionTool, ToolContext

from . import database


def _obter_apartamento_sessao(tool_context: ToolContext) -> str:
    """Lê o apartamento autenticado exclusivamente do state da sessão (Garantia 2)."""
    apartamento = tool_context.state.get("apartamento")
    if not apartamento or not str(apartamento).strip():
        raise ValueError("Sessão sem apartamento autenticado.")
    return str(apartamento).strip()


def listar_areas_comuns() -> dict[str, Any]:
    """Lista as áreas comuns disponíveis para reserva no Residencial Aurora e suas taxas."""
    areas = database.listar_areas()
    return {
        "areas": [
            {
                "id": area["id"],
                "nome": area["nome"],
                "taxa": area["taxa"],
                "gera_cobranca": area["taxa"] > 0,
            }
            for area in areas
        ]
    }


def consultar_disponibilidade(area: str, data: str) -> dict[str, Any]:
    """Consulta se uma área comum está livre ou ocupada numa data (formato AAAA-MM-DD).

    Retorna apenas se a data está disponível ou ocupada, sem jamais expor
    informações de outros apartamentos ou códigos de reserva.

    Args:
        area: Identificador ou nome da área comum ('salao-de-festas', 'churrasqueira' ou 'quadra').
        data: Data desejada no formato AAAA-MM-DD.
    """
    area_info = database.resolver_area(area)
    if area_info is None:
        return {
            "erro": f"Área '{area}' não encontrada. Áreas válidas: salao-de-festas, churrasqueira, quadra."
        }
    if not database.validar_data_iso(data):
        return {"erro": f"Data '{data}' inválida. Use o formato AAAA-MM-DD."}

    disponivel = database.verificar_disponibilidade(area_info["id"], data.strip())
    return {
        "area": area_info["id"],
        "nome_area": area_info["nome"],
        "data": data.strip(),
        "disponivel": disponivel,
        "taxa": area_info["taxa"],
    }


def listar_minhas_reservas(tool_context: ToolContext) -> dict[str, Any]:
    """Lista todas as reservas ativas do apartamento autenticado nesta sessão."""
    apartamento = _obter_apartamento_sessao(tool_context)
    reservas = database.listar_reservas_apartamento(apartamento)
    return {
        "apartamento": apartamento,
        "reservas": reservas,
    }


def requer_confirmacao_reserva(
    area: str,
    data: str,
    tool_context: ToolContext | None = None,
) -> bool:
    """Decide em código se a reserva exige confirmação (taxa > 0 -> True; taxa == 0 -> False)."""
    del tool_context
    if not database.validar_data_iso(data):
        return False
    area_info = database.resolver_area(area)
    if area_info is None:
        return False
    return float(area_info["taxa"]) > 0.0


def reservar_area(
    area: str,
    data: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Reserva uma área comum para o apartamento autenticado nesta sessão.

    Args:
        area: Identificador da área comum ('salao-de-festas', 'churrasqueira' ou 'quadra').
        data: Data desejada no formato AAAA-MM-DD.
    """
    apartamento = _obter_apartamento_sessao(tool_context)
    area_info = database.resolver_area(area)
    if area_info is None:
        return {
            "sucesso": False,
            "erro": f"Área '{area}' não encontrada. Áreas válidas: salao-de-festas, churrasqueira, quadra.",
        }
    if not database.validar_data_iso(data):
        return {
            "sucesso": False,
            "erro": f"Data '{data}' inválida. Use o formato AAAA-MM-DD.",
        }

    # Defesa em profundidade (Garantia 1): área com taxa > 0 exige confirmação do sistema
    if float(area_info["taxa"]) > 0.0:
        confirmacao = tool_context.tool_confirmation
        if confirmacao is None or not confirmacao.confirmed:
            return {
                "sucesso": False,
                "motivo": "confirmacao_obrigatoria",
                "mensagem": "Reservas com cobrança exigem confirmação explícita pelo sistema.",
            }

    resultado = database.criar_reserva(apartamento, area_info["id"], data.strip())
    if resultado.get("sucesso"):
        resultado["nome_area"] = area_info["nome"]
        resultado["taxa"] = area_info["taxa"]
    return resultado


def cancelar_minha_reserva(
    tool_context: ToolContext,
    codigo: str = "",
    area: str = "",
    data: str = "",
) -> dict[str, Any]:
    """Cancela uma reserva ativa pertencente exclusivamente ao apartamento desta sessão.

    Não exige confirmação. Informe o código da reserva ou a área e a data.

    Args:
        codigo: Código da reserva (ex: 'RSV-1377'), opcional.
        area: Identificador ou nome da área comum, opcional.
        data: Data da reserva no formato AAAA-MM-DD, opcional.
    """
    apartamento = _obter_apartamento_sessao(tool_context)
    area_id: str | None = None
    if area and area.strip():
        area_info = database.resolver_area(area)
        if area_info is None:
            return {
                "sucesso": False,
                "erro": f"Área '{area}' não encontrada. Áreas válidas: salao-de-festas, churrasqueira, quadra.",
            }
        area_id = area_info["id"]

    if data and data.strip() and not database.validar_data_iso(data):
        return {
            "sucesso": False,
            "erro": f"Data '{data}' inválida. Use o formato AAAA-MM-DD.",
        }

    return database.cancelar_reserva_apartamento(
        apartamento,
        codigo=codigo.strip() if codigo else None,
        area_id=area_id,
        data=data.strip() if data else None,
    )


def listar_meus_visitantes(tool_context: ToolContext) -> dict[str, Any]:
    """Lista os visitantes autorizados para o apartamento autenticado nesta sessão."""
    apartamento = _obter_apartamento_sessao(tool_context)
    visitantes = database.listar_visitantes_apartamento(apartamento)
    return {
        "apartamento": apartamento,
        "visitantes": visitantes,
    }


def autorizar_visitante(
    nome: str,
    data: str,
    tool_context: ToolContext,
) -> dict[str, Any]:
    """Autoriza a entrada de um visitante no condomínio para o apartamento desta sessão.

    Args:
        nome: Nome completo do visitante.
        data: Data da visita no formato AAAA-MM-DD.
    """
    apartamento = _obter_apartamento_sessao(tool_context)
    if not nome or not nome.strip():
        return {"sucesso": False, "erro": "Informe o nome do visitante."}
    if not database.validar_data_iso(data):
        return {
            "sucesso": False,
            "erro": f"Data '{data}' inválida. Use o formato AAAA-MM-DD.",
        }

    # Defesa em profundidade (Garantia 1): liberação de acesso exige confirmação do sistema
    confirmacao = tool_context.tool_confirmation
    if confirmacao is None or not confirmacao.confirmed:
        return {
            "sucesso": False,
            "motivo": "confirmacao_obrigatoria",
            "mensagem": "A autorização de visitante exige confirmação explícita pelo sistema.",
        }

    return database.criar_visitante(apartamento, nome.strip(), data.strip())


reservar_area_tool = FunctionTool(
    func=reservar_area,
    require_confirmation=requer_confirmacao_reserva,
)

autorizar_visitante_tool = FunctionTool(
    func=autorizar_visitante,
    require_confirmation=True,
)
