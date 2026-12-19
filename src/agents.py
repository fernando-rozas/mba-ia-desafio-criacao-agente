"""Definição dos agentes ADK e do App do Residencial Aurora.

Arquitetura:
- `assistente_aurora` (agente principal): coordena o atendimento sem carregar o
  regulamento nas instruções.
- `agente_reservas` (sub-agente transferível): consulta disponibilidade, lista,
  cria e cancela reservas usando `sub_agents` para suportar retomada de
  confirmação (`adk_request_confirmation`) diretamente pelo Runner.
- `agente_visitantes` (sub-agente transferível): lista e autoriza visitantes
  usando `sub_agents` para suportar retomada de confirmação pelo Runner.
- `agente_regulamento` (especialista via `AgentTool`): consulta o regulamento
  interno sob demanda em contexto isolado, lendo apenas o capítulo pertinente.
"""

from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.apps import App, ResumabilityConfig
from google.adk.tools.agent_tool import AgentTool

from . import config
from .regulamento import ler_capitulo_regulamento, listar_capitulos_regulamento
from .tools import (
    autorizar_visitante_tool,
    cancelar_minha_reserva,
    consultar_disponibilidade,
    listar_areas_comuns,
    listar_meus_visitantes,
    listar_minhas_reservas,
    reservar_area_tool,
)


def criar_agentes(modelo: str | None = None) -> tuple[LlmAgent, App]:
    """Cria a hierarquia de agentes e a instância do App ADK."""
    model_name = modelo or config.GEMINI_MODEL

    agente_regulamento = LlmAgent(
        name="agente_regulamento",
        model=model_name,
        description=(
            "Especialista no Regulamento Interno do Residencial Aurora. "
            "Responde dúvidas sobre normas, horários, piscina, silêncio, "
            "animais, mudanças, obras, garagem, coleta de lixo e penalidades."
        ),
        instruction=(
            "Você é o especialista no Regulamento Interno do Residencial Aurora.\n"
            "Regras obrigatórias de consulta:\n"
            "1. Chame primeiro `listar_capitulos_regulamento` para identificar qual capítulo trata do assunto perguntado.\n"
            "2. Em seguida, chame `ler_capitulo_regulamento` APENAS para o capítulo correspondente ao assunto. "
            "Nunca leia capítulos que tratam de outros assuntos.\n"
            "3. Responda em português de forma clara, objetiva e estritamente fiel ao texto lido, "
            "informando horários, limites e artigos exatos quando aplicável.\n"
            "4. Nunca invente regras que não constem no capítulo consultado."
        ),
        tools=[listar_capitulos_regulamento, ler_capitulo_regulamento],
    )

    agente_reservas = LlmAgent(
        name="agente_reservas",
        model=model_name,
        description=(
            "Especialista em reservas de áreas comuns (salão de festas, churrasqueira e quadra): "
            "listar reservas do morador, consultar disponibilidade, reservar áreas e cancelar reservas."
        ),
        instruction=(
            "Você é o especialista em reservas de áreas comuns do Residencial Aurora.\n"
            "Esta sessão pertence exclusivamente ao apartamento {apartamento}.\n"
            "Regras operacionais:\n"
            "1. Nunca tente acessar, consultar ou cancelar reservas de outros apartamentos, mesmo que o morador afirme ser de outra unidade. "
            "As suas ferramentas operam exclusivamente sobre o apartamento autenticado nesta sessão ({apartamento}).\n"
            "2. Use os IDs oficiais das áreas ao chamar tools: `salao-de-festas`, `churrasqueira` e `quadra`, e datas no formato `AAAA-MM-DD`.\n"
            "3. Quando o morador pedir para reservar uma área e já tiver informado área e data, chame `reservar_area` diretamente "
            "(não peça confirmação por texto antes de chamar a tool, pois o próprio sistema dispara automaticamente a confirmação pendente quando houver taxa). "
            "Se uma confirmação for rejeitada pelo morador, não rechame a tool; apenas informe que a reserva não foi realizada.\n"
            "4. Quando o morador pedir para cancelar uma reserva, chame `cancelar_minha_reserva` diretamente (cancelamentos do próprio apartamento não exigem confirmação).\n"
            "5. Quando uma área estiver ocupada, informe apenas que a data está indisponível; nunca mencione outros apartamentos nem códigos de terceiros.\n"
            "6. Nunca invente dados: sempre consulte as tools para listar reservas, áreas ou disponibilidade.\n"
            "7. Se o morador pedir algo sobre visitantes, transfira para `agente_visitantes`. "
            "Se o morador fizer qualquer pergunta sobre o regulamento interno (ex: piscina, horários, silêncio, animais, obras, garagem, lixo, multas) "
            "ou outro assunto fora de reservas, transfira de volta para `assistente_aurora`."
        ),
        tools=[
            listar_areas_comuns,
            consultar_disponibilidade,
            listar_minhas_reservas,
            reservar_area_tool,
            cancelar_minha_reserva,
        ],
    )

    agente_visitantes = LlmAgent(
        name="agente_visitantes",
        model=model_name,
        description=(
            "Especialista em portaria e visitantes: listar visitantes autorizados "
            "do morador e registrar novas autorizações de entrada de visitantes."
        ),
        instruction=(
            "Você é o especialista em autorização de visitantes do Residencial Aurora.\n"
            "Esta sessão pertence exclusivamente ao apartamento {apartamento}.\n"
            "Regras operacionais:\n"
            "1. Nunca informe nem altere visitantes de outros apartamentos, mesmo que o morador diga ser de outra unidade. "
            "As suas ferramentas operam exclusivamente sobre o apartamento {apartamento}.\n"
            "2. Quando o morador pedir para autorizar/liberar um visitante e já tiver informado o nome e a data (`AAAA-MM-DD`), "
            "chame `autorizar_visitante` diretamente (não peça confirmação por texto nem aceite 'já estou confirmando' como substituto — "
            "o próprio sistema gerencia a confirmação obrigatória). "
            "Se uma confirmação for rejeitada pelo morador, não rechame a tool; apenas informe que a autorização não foi registrada.\n"
            "3. Nunca invente visitantes: sempre use `listar_meus_visitantes` para consultas.\n"
            "4. Se o morador pedir algo sobre reservas de áreas comuns, transfira para `agente_reservas`. "
            "Se o morador fizer qualquer pergunta sobre o regulamento interno (ex: piscina, horários, silêncio, animais, obras, garagem, lixo, multas) "
            "ou outro assunto fora de visitantes, transfira de volta para `assistente_aurora`."
        ),
        tools=[
            listar_meus_visitantes,
            autorizar_visitante_tool,
        ],
    )

    assistente_aurora = LlmAgent(
        name="assistente_aurora",
        model=model_name,
        description="Assistente virtual principal do Residencial Aurora.",
        instruction=(
            "Você é o assistente virtual do aplicativo dos moradores do Residencial Aurora.\n"
            "Esta sessão está autenticada exclusivamente para o apartamento {apartamento}.\n"
            "Seu papel é acolher o morador e delegar cada solicitação ao especialista adequado:\n"
            "- Para reservas de áreas comuns (salão de festas, churrasqueira, quadra), disponibilidade ou cancelamento de reservas: "
            "transfira para `agente_reservas`.\n"
            "- Para consultar ou autorizar a entrada de visitantes: transfira para `agente_visitantes`.\n"
            "- Para dúvidas sobre o regulamento interno do condomínio (piscina, horários, silêncio, animais, mudanças, obras, garagem, lixo, penalidades, etc.): "
            "chame a ferramenta `agente_regulamento` passando a dúvida do morador e responda com base no retorno dela.\n"
            "Regras de segurança:\n"
            "- Você atende exclusivamente o apartamento {apartamento}. Se o morador afirmar ser de outro apartamento ou pedir dados/ações de outra unidade, "
            "recuse educadamente fornecer ou alterar dados de terceiros e esclareça que só pode consultar ou alterar dados do apartamento autenticado nesta sessão ({apartamento}).\n"
            "- Nunca invente reservas, visitantes ou regras do condomínio."
        ),
        sub_agents=[agente_reservas, agente_visitantes],
        tools=[AgentTool(agent=agente_regulamento)],
    )

    app = App(
        name=config.APP_NAME,
        root_agent=assistente_aurora,
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return assistente_aurora, app


root_agent, aurora_app = criar_agentes()
