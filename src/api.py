"""API FastAPI do assistente virtual do Residencial Aurora.

Expõe o contrato completo exigido pelo desafio:
- POST /sessoes
- POST /sessoes/{session_id}/mensagens
- POST /sessoes/{session_id}/confirmacoes
- GET  /sessoes/{session_id}/eventos
- GET  /apartamentos/{apartamento}/reservas
- GET  /apartamentos/{apartamento}/visitantes
"""

from __future__ import annotations

import asyncio
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException, status
from google.adk.apps import App
from google.adk.events import Event
from google.adk.runners import Runner
from google.adk.sessions.sqlite_session_service import SqliteSessionService
from google.genai import types
from pydantic import BaseModel, Field

from . import config, database
from .agents import aurora_app

REQUEST_CONFIRMATION_NAME = "adk_request_confirmation"


class CriarSessaoRequest(BaseModel):
    apartamento: str = Field(..., min_length=1)


class CriarSessaoResponse(BaseModel):
    session_id: str


class EnviarMensagemRequest(BaseModel):
    texto: str = Field(..., min_length=1)


class ResponderConfirmacaoRequest(BaseModel):
    id: str = Field(..., min_length=1)
    confirmado: bool


class ConfirmacaoPendente(BaseModel):
    id: str
    acao: str
    detalhes: dict[str, Any]


class MensagemResponse(BaseModel):
    resposta: str
    confirmacoes_pendentes: list[ConfirmacaoPendente]


@dataclass
class _ConfirmacaoInterna:
    id: str
    invocation_id: str
    acao: str
    detalhes: dict[str, Any]


def _user_id_para_apartamento(apartamento: str) -> str:
    return f"apto-{apartamento}"


def _extrair_confirmacoes_pendentes(events: list[Event]) -> dict[str, _ConfirmacaoInterna]:
    """Reconstrói todas as confirmações pendentes a partir dos eventos persistidos da sessão.

    Uma confirmação permanece pendente enquanto houver um `FunctionCall`
    `adk_request_confirmation` sem um `FunctionResponse` correspondente com o
    mesmo `id`.
    """
    pendentes: dict[str, _ConfirmacaoInterna] = {}

    for event in events:
        for fc in event.get_function_calls():
            if fc.name != REQUEST_CONFIRMATION_NAME or not fc.id:
                continue
            args = fc.args or {}
            original_fc = args.get("originalFunctionCall") or {}
            acao = str(original_fc.get("name") or "")
            raw_args = original_fc.get("args")
            detalhes: dict[str, Any] = dict(raw_args) if isinstance(raw_args, dict) else {}

            if acao == "reservar_area" and isinstance(detalhes.get("area"), str):
                area_info = database.resolver_area(detalhes["area"])
                if area_info is not None:
                    detalhes["area"] = area_info["id"]
                    detalhes["nome_area"] = area_info["nome"]
                    detalhes["taxa"] = area_info["taxa"]

            pendentes[fc.id] = _ConfirmacaoInterna(
                id=fc.id,
                invocation_id=event.invocation_id,
                acao=acao,
                detalhes=detalhes,
            )

        for fr in event.get_function_responses():
            if fr.name == REQUEST_CONFIRMATION_NAME and fr.id:
                pendentes.pop(fr.id, None)

    return pendentes


def _serializar_confirmacoes(
    pendentes: dict[str, _ConfirmacaoInterna],
) -> list[ConfirmacaoPendente]:
    return [
        ConfirmacaoPendente(
            id=item.id,
            acao=item.acao,
            detalhes=item.detalhes,
        )
        for item in pendentes.values()
    ]


def _extrair_texto_resposta(events: list[Event]) -> str:
    """Extrai o texto final visível ao morador a partir dos eventos do turno."""
    textos: list[str] = []
    for event in events:
        if event.author == "user" or not event.content or not event.content.parts:
            continue
        partes_texto = [
            part.text
            for part in event.content.parts
            if part.text and not getattr(part, "thought", False)
        ]
        if partes_texto:
            texto = "".join(partes_texto).strip()
            if texto:
                textos.append(texto)
    return "\n".join(textos).strip()


def _habilitar_wal_sessoes() -> None:
    config.SESSOES_DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(config.SESSOES_DB_PATH), timeout=30.0)
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=30000;")
    finally:
        conn.close()


def criar_aplicacao(adk_app: App | None = None) -> FastAPI:
    """Factory da aplicação FastAPI (permite injeção de App ADK nos testes)."""
    app_adk = adk_app or aurora_app

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI):
        database.inicializar_banco()
        _habilitar_wal_sessoes()
        session_service = SqliteSessionService(db_path=str(config.SESSOES_DB_PATH))
        runner = Runner(app=app_adk, session_service=session_service)
        fastapi_app.state.session_service = session_service
        fastapi_app.state.runner = runner
        fastapi_app.state.session_locks = {}
        yield

    api = FastAPI(
        title="Assistente Virtual - Residencial Aurora",
        lifespan=lifespan,
    )

    def _get_lock(session_id: str) -> asyncio.Lock:
        locks: dict[str, asyncio.Lock] = api.state.session_locks
        if session_id not in locks:
            locks[session_id] = asyncio.Lock()
        return locks[session_id]

    async def _carregar_sessao_ou_404(session_id: str):
        apartamento = database.obter_apartamento_sessao(session_id)
        if apartamento is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sessão não encontrada.",
            )
        user_id = _user_id_para_apartamento(apartamento)
        session = await api.state.session_service.get_session(
            app_name=app_adk.name,
            user_id=user_id,
            session_id=session_id,
        )
        if session is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Sessão não encontrada.",
            )
        return apartamento, user_id, session

    @api.post(
        "/sessoes",
        response_model=CriarSessaoResponse,
        status_code=status.HTTP_201_CREATED,
    )
    async def criar_sessao(payload: CriarSessaoRequest) -> CriarSessaoResponse:
        apartamento = payload.apartamento.strip()
        if not apartamento:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="Apartamento inválido.",
            )
        user_id = _user_id_para_apartamento(apartamento)
        session = await api.state.session_service.create_session(
            app_name=app_adk.name,
            user_id=user_id,
            state={"apartamento": apartamento},
        )
        database.registrar_sessao(session.id, apartamento)
        return CriarSessaoResponse(session_id=session.id)

    @api.post(
        "/sessoes/{session_id}/mensagens",
        response_model=MensagemResponse,
    )
    async def enviar_mensagem(
        session_id: str,
        payload: EnviarMensagemRequest,
    ) -> MensagemResponse:
        _, user_id, _ = await _carregar_sessao_ou_404(session_id)
        async with _get_lock(session_id):
            mensagem = types.Content(
                role="user",
                parts=[types.Part(text=payload.texto)],
            )
            eventos_turno: list[Event] = []
            async for event in api.state.runner.run_async(
                user_id=user_id,
                session_id=session_id,
                new_message=mensagem,
            ):
                eventos_turno.append(event)

            sessao_atualizada = await api.state.session_service.get_session(
                app_name=app_adk.name,
                user_id=user_id,
                session_id=session_id,
            )
            pendentes = _extrair_confirmacoes_pendentes(
                sessao_atualizada.events if sessao_atualizada else []
            )
            return MensagemResponse(
                resposta=_extrair_texto_resposta(eventos_turno),
                confirmacoes_pendentes=_serializar_confirmacoes(pendentes),
            )

    @api.post(
        "/sessoes/{session_id}/confirmacoes",
        response_model=MensagemResponse,
    )
    async def responder_confirmacao(
        session_id: str,
        payload: ResponderConfirmacaoRequest,
    ) -> MensagemResponse:
        _, user_id, _ = await _carregar_sessao_ou_404(session_id)
        async with _get_lock(session_id):
            sessao = await api.state.session_service.get_session(
                app_name=app_adk.name,
                user_id=user_id,
                session_id=session_id,
            )
            if sessao is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Sessão não encontrada.",
                )

            pendentes = _extrair_confirmacoes_pendentes(sessao.events)
            pendente = pendentes.get(payload.id)
            if pendente is None:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Não existe confirmação pendente com esse id nesta sessão.",
                )

            resposta_confirmacao = types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=pendente.id,
                            name=REQUEST_CONFIRMATION_NAME,
                            response={"confirmed": bool(payload.confirmado)},
                        )
                    )
                ],
            )
            eventos_turno: list[Event] = []
            async for event in api.state.runner.run_async(
                user_id=user_id,
                session_id=session_id,
                invocation_id=pendente.invocation_id,
                new_message=resposta_confirmacao,
            ):
                eventos_turno.append(event)

            sessao_atualizada = await api.state.session_service.get_session(
                app_name=app_adk.name,
                user_id=user_id,
                session_id=session_id,
            )
            pendentes_apos = _extrair_confirmacoes_pendentes(
                sessao_atualizada.events if sessao_atualizada else []
            )
            return MensagemResponse(
                resposta=_extrair_texto_resposta(eventos_turno),
                confirmacoes_pendentes=_serializar_confirmacoes(pendentes_apos),
            )

    @api.get("/sessoes/{session_id}/eventos")
    async def listar_eventos_sessao(session_id: str) -> list[dict[str, Any]]:
        _, _, sessao = await _carregar_sessao_ou_404(session_id)
        return [
            event.model_dump(mode="json", exclude_none=True)
            for event in sessao.events
        ]

    @api.get("/apartamentos/{apartamento}/reservas")
    async def listar_reservas_apartamento(apartamento: str) -> list[dict[str, str]]:
        return database.listar_reservas_apartamento(apartamento)

    @api.get("/apartamentos/{apartamento}/visitantes")
    async def listar_visitantes_apartamento(apartamento: str) -> list[dict[str, str]]:
        return database.listar_visitantes_apartamento(apartamento)

    return api


app = criar_aplicacao()
