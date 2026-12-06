# Como a stack de observabilidade funciona

Documento de explicação do Projeto Final de Fundamentos de Observabilidade.

---

## 1. Arquitetura

A stack tem três camadas bem separadas: quem **gera** os sinais (as
aplicações), quem **coleta e guarda** (Alloy, Loki, Tempo, Prometheus) e quem
**mostra** (Grafana).

```
┌──────────────────────────────────────────────────────────────────────────┐
│                            APLICAÇÃO                                      │
│                                                                           │
│   loadgen ──HTTP──▶ storefront ──HTTP (traceparent)──▶ catalog            │
│                     :8000                              :8000              │
└────────┬───────────────────┬───────────────────────────────┬─────────────┘
         │                   │                               │
    logs │ (stdout)   traces │ (OTLP/HTTP :4318)     métricas │ (/metrics)
         │                   │                               │
         ▼                   ▼                               │ scrape (pull)
   ┌─────────────────────────────────┐                       │
   │            ALLOY                │                       │
   │  discovery.docker → loki.source │              ┌────────┴─────────┐
   │  otelcol.receiver.otlp          │              │   PROMETHEUS     │
   └────────┬───────────────┬────────┘              │      :9090       │
            │ push          │ push (OTLP/gRPC)      └────────┬─────────┘
            ▼               ▼                                │
      ┌──────────┐    ┌──────────┐                           │
      │   LOKI   │    │  TEMPO   │                           │
      │  :3100   │    │  :3200   │                           │
      └────┬─────┘    └────┬─────┘                           │
           │               │                                 │
           └───────────────┴──────────┬──────────────────────┘
                                      ▼
                              ┌───────────────┐
                              │    GRAFANA    │
                              │     :3000     │
                              └───────────────┘
```

### Quem fala com quem

| Origem | Destino | Protocolo / porta | Modelo |
|---|---|---|---|
| `loadgen` | `storefront` | HTTP :8000 | — |
| `storefront` | `catalog` | HTTP :8000 (com header `traceparent`) | — |
| `storefront`, `catalog` | `alloy` | OTLP/HTTP :4318 | **push** |
| `alloy` | `loki` | HTTP :3100 (`/loki/api/v1/push`) | **push** |
| `alloy` | `tempo` | OTLP/gRPC :4317 | **push** |
| `prometheus` | `storefront`, `catalog` | HTTP :8000 `/metrics` | **pull** |
| `grafana` | `prometheus`, `loki`, `tempo` | HTTP :9090 / :3100 / :3200 | consulta |
| `alloy` | socket do Docker | `/var/run/docker.sock` | leitura de logs |

---

## 2. Responsabilidades de cada componente

| Componente | Papel | O que faz exatamente |
|---|---|---|
| **storefront / catalog** | **Geram** os três sinais | Escrevem logs JSON em stdout, expõem `/metrics` e exportam spans por OTLP |
| **loadgen** | Gera carga | Bate na aplicação continuamente para sempre existir o que observar |
| **Alloy** | **Coleta** logs e traces | Lê o stdout dos containers pelo socket do Docker e os envia ao Loki; recebe spans por OTLP e os repassa ao Tempo |
| **Loki** | **Guarda** os logs | Indexa por *labels* (não pelo conteúdo) e armazena as linhas comprimidas |
| **Tempo** | **Guarda** os traces | Armazena os spans, indexados por `trace_id` |
| **Prometheus** | **Coleta e guarda** as métricas | Faz scrape do `/metrics` de cada app a cada 5s e guarda as séries temporais |
| **Grafana** | **Mostra** tudo | Consulta os três backends e correlaciona os sinais entre si |

O ponto de arquitetura mais importante é que **o Alloy é o único coletor**: as
aplicações não falam com o Loki nem com o Tempo diretamente. Se amanhã o
backend de traces mudar, só a configuração do Alloy muda — as aplicações não.

A exceção é o Prometheus, e ela é deliberada: métricas funcionam em modelo
**pull**, então é o Prometheus que vai até a aplicação, e não o contrário.

---

## 3. O caminho de cada sinal

### 3.1 Logs — push, via Alloy

1. A aplicação escreve uma linha **JSON em stdout** (`app/obs.py`, classe
   `JsonFormatter`). Cada linha carrega `timestamp`, `level`, `service`,
   `message` e, quando há um span ativo, **`trace_id` e `span_id`**.
2. O Docker captura o stdout do container.
3. O `discovery.docker` do Alloy lista os containers em execução. O
   `discovery.relabel` **mantém apenas os que têm o label `logging=alloy`** e
   transforma o label `service` do compose no label `service_name` do Loki.
4. O `loki.source.docker` lê as linhas pelo socket do Docker.
5. O `loki.process` extrai o campo `level` do JSON e o promove a label, para
   dar para filtrar por nível no Grafana. A linha original continua inteira.
6. O `loki.write` faz **push** para `http://loki:3100/loki/api/v1/push`.
7. O Grafana consulta o Loki com LogQL (ex.: `{service_name="storefront"}`).

**Por que JSON e não texto solto:** porque o `trace_id` precisa sair num
formato estável e previsível. A regex do `derivedFields` no datasource do Loki
procura exatamente `"trace_id":"(\w+)"` — é isso que transforma o valor num
link clicável para o Tempo.

### 3.2 Métricas — pull, direto

1. A aplicação mantém um `Counter` e um `Histogram` em memória, atualizados por
   um middleware a cada requisição (`app/obs.py`).
2. A rota `/metrics` renderiza o estado atual no formato de exposição do
   Prometheus.
3. O Prometheus, a cada **5 segundos**, faz **pull** em `storefront:8000/metrics`
   e `catalog:8000/metrics` (alvos em `prometheus/prometheus.yml`).
4. Cada amostra é gravada no TSDB com os labels da série mais o `service_name`
   adicionado pelo próprio scrape config.
5. O Grafana consulta com PromQL.

**Nota sobre o histograma:** o `Histogram` gera três séries —
`http_request_duration_seconds_bucket`, `_sum` e `_count`. O painel de latência
usa `histogram_quantile()` sobre os buckets; é uma aproximação baseada nos
limites de bucket, não o percentil exato.

### 3.3 Traces — push, via Alloy

1. O `FastAPIInstrumentor` abre um span automaticamente a cada requisição
   recebida; o `HTTPXClientInstrumentor` abre um span a cada chamada HTTP de
   saída e **injeta o header `traceparent`** (padrão W3C Trace Context).
2. Quando o `catalog` recebe a requisição do `storefront`, a instrumentação lê
   esse header e continua o **mesmo trace**, em vez de começar outro. É isso
   que faz um trace único atravessar os dois serviços (*context propagation*).
3. O código ainda abre **spans manuais** (`pedido.processar`,
   `pagamento.autorizar`, `db.query`, `reserva.validacao`) com atributos e
   eventos, para dar significado de negócio ao trace.
4. O `BatchSpanProcessor` acumula spans e os exporta em lotes por
   **OTLP/HTTP para `http://alloy:4318/v1/traces`**.
5. O `otelcol.receiver.otlp` do Alloy recebe, o `otelcol.processor.batch`
   reagrupa e o `otelcol.exporter.otlp` envia ao Tempo por **OTLP/gRPC :4317**.
6. O Grafana consulta o Tempo por `trace_id` ou por TraceQL.

---

## 4. Decisões de instrumentação

### O que escolhemos **medir** (métricas)

Seguimos o **padrão RED**, que é o conjunto mínimo para descrever a saúde de um
serviço que atende requisições:

| Métrica | Tipo | Labels | Por quê |
|---|---|---|---|
| `http_requests_total` | Counter | `method`, `route`, `status` | **Rate** e **Errors** saem daqui: a taxa é a derivada do contador, e a taxa de erro é a fatia com `status=5xx` |
| `http_request_duration_seconds` | Histogram | `method`, `route` | **Duration**: permite p50/p95/p99 por rota |

**A decisão mais importante foi o label `route`.** Ele guarda o *template* da
rota (`/produtos/{produto_id}`) e não a URL concreta (`/produtos/42`). Se
usássemos a URL, cada id viraria uma série temporal nova e a cardinalidade
explodiria — é o erro clássico que derruba um Prometheus.

Pelo mesmo motivo **não** colocamos `trace_id` nem id de usuário como label de
métrica. Identificadores de alta cardinalidade pertencem a logs e traces, não a
métricas.

Também deixamos `/metrics` e `/health` fora da contagem: são ruído operacional
e distorceriam a taxa de requisições.

### O que escolhemos **logar**

- **Uma linha por requisição**, no middleware, com método, rota, status e
  duração. É o "log de acesso", a base para investigar qualquer coisa.
- **Eventos de negócio** que explicam um erro: estoque insuficiente, pagamento
  recusado, produto inexistente. Um `409` no painel não diz nada sozinho; o log
  diz *qual produto* e *quanto estoque havia*.
- **Sempre com `trace_id`**, quando há um span ativo. Sem isso, log e trace
  seriam dois mundos separados e a correlação não existiria.
- Em **JSON**, para serem consultáveis por campo e não só por texto.

O que decidimos **não** logar: corpo de requisição e resposta. Volume alto,
valor baixo, e risco de vazar dado sensível para dentro do Loki.

### O que escolhemos **tracear**

- **Auto-instrumentação** do FastAPI e do HTTPX, que já cobre a borda de cada
  serviço e a propagação de contexto entre eles — é o que dá mais retorno pelo
  menor esforço.
- **Spans manuais** onde a auto-instrumentação não enxerga nada:
  - `db.query` — isola o tempo "de banco" dentro do request. Sem esse span, um
    request lento não diz se a lentidão é da aplicação ou da consulta.
  - `pagamento.autorizar` — a dependência externa lenta e instável do fluxo.
  - `pedido.processar` / `reserva.validacao` — agrupam as etapas de negócio.
- **Eventos** (`estoque.insuficiente`, `pagamento.recusado`,
  `pedido.confirmado`) em vez de spans, quando o que importa é *o instante em
  que algo aconteceu* e não uma duração.
- **Atributos** com os identificadores de negócio (`produto.id`,
  `reserva.quantidade`): são exatamente os campos de alta cardinalidade que não
  cabem numa métrica, mas que são o que se procura num trace.

### A decisão que amarra os três: `OTEL_SERVICE_NAME` = label `service`

No `compose.yaml`, cada aplicação tem `OTEL_SERVICE_NAME` com **o mesmo valor**
do label `service` do container. Esse valor vira:

- o `service.name` do **trace**, no Tempo;
- o label `service_name` do **log**, no Loki (via relabel do Alloy);
- o label `service_name` da **métrica**, no Prometheus (via scrape config).

É esse nome único que permite navegar de um sinal ao outro. Se os três
divergirem, cada pilar continua funcionando isoladamente — mas a observabilidade
vira três silos, que é exatamente o problema que a stack deveria resolver.

### Correlação configurada nos dois sentidos

- **Log → Trace**: `derivedFields` no datasource do Loki, com a regex
  `"trace_id":"(\w+)"` apontando para o datasource do Tempo.
- **Trace → Log**: `tracesToLogsV2` no datasource do Tempo, mapeando a tag
  `service.name` do span para o label `service_name` do Loki.

---

## 5. Como a aplicação funciona

É uma loja online minimalista, dividida em dois serviços para que exista uma
chamada entre processos — e, portanto, um trace distribuído de verdade.

**`storefront`** é a porta de entrada, a única exposta no host (`:8080`). Não
tem dados próprios: toda resposta vem do `catalog`. Oferece listagem de
produtos, detalhe de produto, criação de pedido e uma rota `/erro` que falha de
propósito, para existir taxa de erro no painel.

**`catalog`** é o dono dos dados. Mantém um catálogo de quatro produtos em
memória, com estoque, e simula o custo de ir ao banco (`db.query`). Só é
alcançável pela rede interna do compose.

Uma tarefa em segundo plano **repõe o estoque a cada 45 segundos**. Isso não é
detalhe de implementação, é decisão de observabilidade: sem reposição o gerador
de tráfego esvazia o catálogo em menos de um minuto e, daí em diante, todo
pedido falha com `409`. O painel perderia o caminho de sucesso e a taxa de erro
deixaria de significar qualquer coisa. O produto 3 nasce e permanece zerado de
propósito, para existir uma fonte estável de erro de negócio.

O fluxo mais interessante é `POST /pedidos`:

1. o `storefront` abre o span `pedido.processar`;
2. chama o `catalog` para reservar estoque — o span `reserva.validacao` pode
   emitir o evento `estoque.insuficiente` e devolver `409`;
3. abre o span `pagamento.autorizar`, que dorme entre 50 e 600 ms e falha em
   ~8% das vezes com `402`.

Essa variação é deliberada: produz latência irregular, erros `4xx` e `5xx` e
caminhos diferentes dentro do mesmo trace — ou seja, dá ao painel RED, ao Loki e
ao Tempo algo real para mostrar.

**`loadgen`** é um loop de `curl` que exercita esses caminhos continuamente,
incluindo a rota de erro em ~20% das iterações.

---

## 6. Itens de complexidade

O enunciado dá quatro exemplos de complexidade que valem o bônus. O projeto
tem os quatro, e cada um está descrito acima:

| Item do enunciado | Onde está no projeto |
|---|---|
| Mais de um serviço com *context propagation* | `storefront` chama `catalog` por HTTP; o `traceparent` viaja no header e um único trace cobre os dois (seção 3.3 e print 04) |
| Dashboard provisionado com os sinais relevantes | `grafana/dashboards/red.json`: painel RED (*Rate*, *Errors*, *Duration*), p95 por rota e um painel de logs, provisionado por arquivo — ninguém precisa importar nada |
| Correlação entre os sinais | `derivedFields` leva do log ao trace; `tracesToLogsV2` leva do trace ao log (seção 4, "Correlação configurada nos dois sentidos") |
| Spans manuais com atributos e eventos | `pedido.processar`, `pagamento.autorizar`, `reserva.validacao`, `db.query` e `estoque.reposicao`, com atributos (`db.rows_affected`, `pedido.produto_id`, `pagamento.gateway`) e eventos (`estoque.insuficiente`, `pedido.confirmado`, `pagamento.recusado`) — seção 4 |

A aplicação também **não é a da Aula 6**: foi escrita para este projeto, o que
evita o teto de 90% previsto no enunciado.

---

## 7. Evidências

As capturas estão em [`evidencias/`](evidencias/), tiradas com a stack rodando
em `localhost:3000`:

| Arquivo | O que mostra |
|---|---|
| `01-docker-compose-ps.png` | os 8 serviços `Up`, com `storefront`, `catalog`, `loki`, `tempo`, `prometheus` e `grafana` `healthy` |
| `02-metricas-grafana.png` | o dashboard RED completo: *Rate*, *Errors*, *Duration*, requisições por status, os stats e o p95 por rota |
| `03-logs-grafana.png` | o painel de logs do Loki, com as linhas JSON e o `trace_id` em cada uma |
| `04-traces-grafana.png` | um `POST /pedidos` no Tempo: 13 spans, 598 ms, atravessando `storefront` → `catalog` |
| `05-correlacao-log-trace.png` | uma linha de log expandida, com **Links → `trace_id` → "Ver trace no Tempo"** |

O arquivo `01-docker-compose-ps.txt` guarda a mesma listagem em texto, como
apoio à captura de tela.

### Lendo o print 04

É o que melhor resume a instrumentação. A cascata mostra, de cima para baixo:

```
storefront  POST /pedidos                          597,92 ms
  pedido.processar                                 596,24 ms   (span manual)
    POST                                            38,78 ms   (httpx, propaga o contexto)
      catalog  POST /catalogo/produtos/{id}/reserva 37,36 ms   ← outro serviço, mesmo trace
        reserva.validacao                           35,47 ms   (span manual)
        db.query                                    35,33 ms   (span manual)
    pagamento.autorizar                            555,47 ms   (span manual)
```

Os 555 ms do `pagamento.autorizar` contra 37 ms do `catalog` respondem, de
relance, a pergunta que as métricas sozinhas não respondem: *onde* foi o tempo.
É exatamente para isso que os spans manuais existem — sem eles, a
auto-instrumentação mostraria só "o request demorou 598 ms".
