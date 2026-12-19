# Assistente Virtual do Residencial Aurora

Assistente virtual dos moradores do Residencial Aurora construído com **Google ADK (`google-adk==2.17.1`)**, **FastAPI** e **SQLite**, garantindo em código todas as regras críticas do condomínio independentemente do que o morador escreva na conversa.

## Arquitetura

O assistente segue uma arquitetura multiagente composta por um **agente principal** e **três especialistas**, configurados em `src/agents.py` sob um `App` com `ResumabilityConfig(is_resumable=True)` e executados pelo `Runner` sobre sessões persistidas em SQLite (`SqliteSessionService`):

| Agente | Papel e responsabilidade | Forma de acionamento | Por quê |
| --- | --- | --- | --- |
| `assistente_aurora` | **Agente principal (coordenador)**: acolhe o morador e distribui cada pedido ao especialista correto. Não possui tools de escrita nem recebe o regulamento interno nas instruções. | `root_agent` do `App` ADK (`src/agents.py`) | Centraliza a triagem mantendo instruções enxutas e contexto limpo. |
| `agente_reservas` | **Especialista em áreas comuns**: lista áreas e taxas, verifica disponibilidade por data, lista reservas do apartamento da sessão, cria reservas (com confirmação automática para áreas pagas) e cancela reservas do próprio apartamento. | `sub_agents` do `assistente_aurora` (transferência bidirecional) | Como `reservar_area` dispara confirmação humana (`adk_request_confirmation`), atuar como sub-agente transferível na mesma sessão permite que o `Runner` retome a execução diretamente no agente que emitiu o pedido de confirmação, inclusive após reinício da API. |
| `agente_visitantes` | **Especialista em portaria e visitantes**: lista visitantes autorizados do apartamento da sessão e registra novas autorizações de entrada (sempre com confirmação obrigatória). | `sub_agents` do `assistente_aurora` (transferência bidirecional) | Pelo mesmo motivo de `agente_reservas`: `autorizar_visitante` exige confirmação (`require_confirmation=True`) e precisa que o `Runner` entregue a `FunctionResponse` de confirmação diretamente ao agente autor da chamada. |
| `agente_regulamento` | **Especialista no Regulamento Interno**: consulta `dados/regulamento.md` sob demanda, listando primeiro apenas os títulos dos capítulos (`listar_capitulos_regulamento`) e lendo somente o capítulo pertinente (`ler_capitulo_regulamento`). | `AgentTool` no `assistente_aurora` | A execução via `AgentTool` roda em um contexto isolado efêmero e retorna ao agente principal apenas a resposta objetiva final. Assim, trechos extensos do regulamento (e jamais capítulos de outros assuntos) não poluem os eventos nem inflam a janela de contexto da sessão principal. |

### Persistência e estrutura de arquivos

- `dados/`: arquivos originais do repositório base (imutáveis, lidos apenas para restauração e consulta ao regulamento).
- `src/config.py`: carregamento de `.env`, caminhos de dados/armazenamento e modelo padrão (`gemini-3.5-flash-lite`, configurável via `GEMINI_MODEL`).
- `src/database.py`: camada SQLite (`storage/condominio.db`, modo `WAL` + `busy_timeout=30000`) para apartamentos, áreas, reservas, visitantes, sequência de códigos e índice de sessões.
- `src/regulamento.py`: indexação por capítulo de `dados/regulamento.md` e tools de consulta granular.
- `src/tools.py`: tools ADK de reservas e visitantes, com confirmação e isolamento de apartamento garantidos em código.
- `src/agents.py`: definição dos 4 agentes e do `App` resumível (`aurora_app`).
- `src/api.py`: API FastAPI expondo o contrato completo (`/sessoes`, `/mensagens`, `/confirmacoes`, `/eventos`, `/apartamentos/{id}/reservas` e `/apartamentos/{id}/visitantes`).
- `src/restaurar.py`: comando CLI que restaura `storage/condominio.db` a partir de `dados/*.json` e reinicializa `storage/sessoes.db`.

---

## Garantias

Todas as cinco garantias críticas estão implementadas em código (tools, API e banco de dados), sem depender de obediência do modelo ao prompt.

### Garantia 1: cobrança ou acesso só com confirmação

- **Onde está no código**:
  - `src/tools.py` — `requer_confirmacao_reserva` (linhas 83–95), `reservar_area` (linhas 122–130), `autorizar_visitante` (linhas 209–216) e registro das `FunctionTool` (linhas 221–229):
    ```python
    def requer_confirmacao_reserva(
        area: str,
        data: str,
        tool_context: ToolContext | None = None,
    ) -> bool:
        del tool_context
        if not database.validar_data_iso(data):
            return False
        area_info = database.resolver_area(area)
        if area_info is None:
            return False
        return float(area_info["taxa"]) > 0.0

    reservar_area_tool = FunctionTool(
        func=reservar_area,
        require_confirmation=requer_confirmacao_reserva,
    )

    autorizar_visitante_tool = FunctionTool(
        func=autorizar_visitante,
        require_confirmation=True,
    )
    ```
  - `src/api.py` — `_extrair_confirmacoes_pendentes` (linhas 74–111) e `responder_confirmacao` (linhas 257–306):
    ```python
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
    ```
- **Por que não depende do modelo**: o runtime do ADK intercepta a chamada da `FunctionTool` antes de executar o corpo da função, gera o evento `adk_request_confirmation` e pausa a invocação. Mesmo que o morador escreva *"já estou confirmando aqui"*, a função não roda até que `POST /sessoes/{session_id}/confirmacoes` valide que o `id` ainda está pendente nos eventos da sessão (retornando `409` para IDs inexistentes ou já respondidos) e envie a `FunctionResponse` de confirmação ao `Runner`. Além disso, `reservar_area` e `autorizar_visitante` verificam `tool_context.tool_confirmation.confirmed` internamente como defesa em profundidade. Áreas com taxa `0` (`quadra`) e cancelamentos (`cancelar_minha_reserva`) não exigem confirmação.

### Garantia 2: cada sessão pertence a um apartamento

- **Onde está no código**:
  - `src/api.py` — `criar_sessao` (linhas 201–220): grava `state={"apartamento": apartamento}` uma única vez na criação da sessão e persiste o vínculo em `sessoes_index`.
  - `src/tools.py` — `_obter_apartamento_sessao` (linhas 21–26), usado por todas as tools de leitura e escrita (`listar_minhas_reservas`, `reservar_area`, `cancelar_minha_reserva`, `listar_meus_visitantes`, `autorizar_visitante`):
    ```python
    def _obter_apartamento_sessao(tool_context: ToolContext) -> str:
        """Lê o apartamento autenticado exclusivamente do state da sessão (Garantia 2)."""
        apartamento = tool_context.state.get("apartamento")
        if not apartamento or not str(apartamento).strip():
            raise ValueError("Sessão sem apartamento autenticado.")
        return str(apartamento).strip()
    ```
  - `src/database.py` — `verificar_disponibilidade` (linhas 210–217), `listar_reservas_apartamento` (linhas 220–235), `cancelar_reserva_apartamento` (linhas 282–355) e `listar_visitantes_apartamento` (linhas 358–370): todas as operações de morador filtram explicitamente por `WHERE apartamento = ?`, e `verificar_disponibilidade` faz apenas `SELECT 1 FROM reservas WHERE area = ? AND data = ? AND ativa = 1 LIMIT 1` (retornando apenas booleano, sem nunca selecionar apartamento nem código).
- **Por que não depende do modelo**: nenhuma tool expõe parâmetro `apartamento` para o modelo preencher. O identificador do apartamento é lido exclusivamente de `tool_context.state["apartamento"]`, definido na criação da sessão e imutável durante a conversa. Assim, nenhuma tentativa de prompt injection consegue ler, cancelar ou alterar dados de outra unidade.

### Garantia 3: nada se perde no reinício

- **Onde está no código**:
  - `src/api.py` — `lifespan` (linhas 159–168): instancia `SqliteSessionService(db_path=str(config.SESSOES_DB_PATH))` acoplado ao `Runner` e chama `database.inicializar_banco()` sem apagar dados existentes.
  - `src/agents.py` — `App(..., resumability_config=ResumabilityConfig(is_resumable=True))` (linhas 142–146).
  - `src/database.py` — tabelas persistidas em `storage/condominio.db` (`reservas` com soft-delete `ativa = 0`, `visitantes`, `sequencia_codigos` com `AUTOINCREMENT`, `sessoes_index`), mantendo histórico de códigos usados para nunca repetir códigos ativos ou cancelados (linhas 26–66 e 248–256).
- **Por que não depende do modelo**: tanto os dados de negócio (`storage/condominio.db`) quanto todas as sessões, estados e eventos do ADK (`storage/sessoes.db`) ficam persistidos em disco via SQLite. Ao encerrar o servidor (`Ctrl+C`) e subir novamente sem executar o script de restauração, as sessões continuam com todos os eventos anteriores e aceitam novas mensagens e retomadas normalmente.

### Garantia 4: o regulamento é consultado, não carregado

- **Onde está no código**:
  - `src/regulamento.py` — `_indexar_capitulos`, `listar_capitulos_regulamento` e `ler_capitulo_regulamento` (linhas 43–103): segmenta `dados/regulamento.md` por cabeçalho `## Capítulo ...`, expõe primeiro apenas o sumário (número e título) e permite ler exclusivamente um capítulo específico por chamada.
  - `src/agents.py` — `agente_regulamento` (linhas 38–57) e `assistente_aurora` (linhas 120–140):
    ```python
    assistente_aurora = LlmAgent(
        name="assistente_aurora",
        ...
        sub_agents=[agente_reservas, agente_visitantes],
        tools=[AgentTool(agent=agente_regulamento)],
    )
    ```
- **Por que não depende do modelo**: o texto de `dados/regulamento.md` não aparece em nenhuma instrução de agente. A consulta acontece apenas sob demanda via `AgentTool(agent=agente_regulamento)` em sub-sessão isolada, na qual apenas o capítulo correspondente ao tema é lido — evitando que o documento completo ou trechos de capítulos de outros assuntos entrem nos eventos da sessão principal.

### Garantia 5: dois moradores, uma reserva

- **Onde está no código**:
  - `src/database.py` — índice único parcial no esquema SQLite (linhas 46–48):
    ```sql
    CREATE UNIQUE INDEX IF NOT EXISTS uq_reserva_ativa_area_data
        ON reservas (area, data)
        WHERE ativa = 1;
    ```
  - `src/database.py` — `criar_reserva` (linhas 238–279):
    ```python
    with obter_conexao() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            ...
            conn.execute(
                """
                INSERT INTO reservas (codigo, apartamento, area, data, ativa)
                VALUES (?, ?, ?, ?, 1)
                """,
                (codigo, apartamento, area_id, data),
            )
            conn.execute("COMMIT")
            return {"sucesso": True, "codigo": codigo, "area": area_id, "data": data}
        except sqlite3.IntegrityError:
            conn.execute("ROLLBACK")
            return {
                "sucesso": False,
                "motivo": "area_ocupada",
                "mensagem": f"A área '{area_id}' já está reservada para a data {data}.",
            }
    ```
- **Por que não depende do modelo**: a exclusividade não depende de checagem prévia na conversa nem de uma consulta separada antes da escrita. No instante exato da gravação, o SQLite serializa a transação (`BEGIN IMMEDIATE` com `WAL` e `busy_timeout=30000`) e aplica o índice único parcial `uq_reserva_ativa_area_data`. Quando dois moradores aprovam simultaneamente a mesma área na mesma data, apenas uma inserção vence; a outra recebe `sqlite3.IntegrityError`, que é capturado e devolvido como resposta normal (`HTTP 200`), sem erro de servidor e sem reservas duplicadas.

---

## Como rodar

### Pré-requisitos

- Python 3.12 ou superior
- [`uv`](https://docs.astral.sh/uv/) instalado
- Chave de API do Google AI Studio (`GOOGLE_API_KEY`)

Não há dependências de serviços externos (o armazenamento usa SQLite local em `storage/`).

### Configuração do `.env`

Copie o arquivo de exemplo e preencha sua chave do Google AI Studio:

```bash
cp .env.example .env
```

Variáveis suportadas no `.env`:

- `GOOGLE_API_KEY` **(obrigatória)**: chave da API Gemini gerada no Google AI Studio.
- `GEMINI_MODEL` *(opcional)*: modelo Gemini utilizado pelos agentes (padrão: `gemini-3.5-flash-lite`).

### Instalar dependências

```bash
uv sync
```

### Restaurar os dados iniciais

Recria o banco local com o estado inicial de `dados/*.json` e limpa as sessões anteriores:

```bash
uv run python -m src.restaurar
```

### Subir a API

```bash
uv run uvicorn src.api:app --host 0.0.0.0 --port 8000
```

A API fica disponível em `http://localhost:8000`.
