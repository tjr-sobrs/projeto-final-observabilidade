# Projeto Final — Fundamentos de Observabilidade

Uma loja online dividida em dois serviços, instrumentada com os três pilares
(logs, métricas e traces), mais a stack completa de observabilidade.

**Tudo sobe com um único comando. Não há `.env`, nem nenhum passo manual depois.**

```bash
docker compose up
```

> Na primeira execução o Docker precisa baixar as imagens e construir a imagem
> da aplicação — leva alguns minutos. Depois disso, sobe em segundos.

---

## Equipe

| Integrante | GitHub |
|---|---|
| Tiago Sobreira | [@tjr-sobrs](https://github.com/tjr-sobrs) |
| Alan Garcia da Silva Santos | [@AlanGarci4](https://github.com/AlanGarci4) |
| Daniel Arrais | [@danielarrais](https://github.com/danielarrais) |
| José Gomes | [@jsgomesjr](https://github.com/jsgomesjr) |
| Túlio Coimbra | [@tuliocoimbra](https://github.com/tuliocoimbra) |

---

## Acessos

| O quê | URL | Credenciais |
|---|---|---|
| **Grafana** | <http://localhost:3000> | `admin` / `admin` (o login anônimo já está habilitado, então a tela nem aparece) |
| Aplicação (storefront) | <http://localhost:8080> | — |
| Prometheus | <http://localhost:9090> | — |
| Tempo (API) | <http://localhost:3200> | — |
| Loki (API) | <http://localhost:3100> | — |
| UI do Alloy | <http://localhost:12345> | — |

---

## Onde olhar cada sinal no Grafana

O dashboard **`Projeto Final → Projeto Final - RED + Logs`** já vem provisionado
e reúne métricas e logs na mesma tela. Caminho direto:
<http://localhost:3000/d/projeto-final-red>

| Sinal | Onde | O que procurar |
|---|---|---|
| **Métricas** | Dashboard, linha "Métricas (Prometheus)" | Painéis *Rate*, *Errors* e *Duration* (padrão RED), além de requisições por status |
| **Logs** | Dashboard, linha "Logs (Loki)" — ou **Explore → Loki** com `{service_name="storefront"}` | Linhas JSON com `level`, `message`, `duration_ms` e `trace_id` |
| **Traces** | **Explore → Tempo → Search** | Filtre por `Service Name = storefront` e abra qualquer trace |

### A correlação entre os sinais (está configurada nos dois sentidos)

- **Log → Trace**: no painel de logs, expanda uma linha e clique no botão
  **"Ver trace no Tempo"** ao lado do `trace_id`. O trace daquela requisição
  abre ao lado.
- **Trace → Log**: num trace aberto no Tempo, clique no ícone de logs de
  qualquer span. O Grafana busca no Loki os logs daquele serviço na janela de
  tempo do span.

---

## Gerando tráfego

**Não é preciso fazer nada**: o serviço `loadgen` sobe junto com a stack e bate
na aplicação continuamente (listagens, consultas, pedidos e, de vez em quando,
uma rota que falha de propósito). Assim sempre há o que observar no Grafana.

Para gerar tráfego manualmente, à parte:

```bash
curl http://localhost:8080/produtos
```

```bash
curl -X POST "http://localhost:8080/pedidos?produto_id=2&quantidade=1"
```

```bash
curl http://localhost:8080/erro
```

Para parar ou reativar o gerador automático:

```bash
docker compose stop loadgen
```

---

## Endpoints da aplicação

### storefront — porta 8080 (a porta de entrada)

| Método | Rota | O que faz |
|---|---|---|
| GET | `/` | Lista as rotas disponíveis |
| GET | `/produtos` | Lista o catálogo (chama o `catalog`) |
| GET | `/produtos/{id}` | Detalhe de um produto; `404` para id inexistente |
| POST | `/pedidos?produto_id=&quantidade=` | Reserva estoque e "autoriza" o pagamento; pode devolver `409` (estoque) ou `402` (pagamento recusado) |
| GET | `/erro` | Falha de propósito com `500`, para haver taxa de erro |
| GET | `/metrics` | Métricas no formato Prometheus |
| GET | `/health` | Healthcheck |

### catalog — apenas na rede interna

| Método | Rota | O que faz |
|---|---|---|
| GET | `/catalogo/produtos` | Lista os produtos |
| GET | `/catalogo/produtos/{id}` | Detalhe de um produto |
| POST | `/catalogo/produtos/{id}/reserva?quantidade=` | Reserva estoque |
| GET | `/metrics`, `/health` | Métricas e healthcheck |

O `catalog` **não é exposto no host de propósito**: ele só é alcançado pelo
`storefront`, e é justamente essa chamada entre serviços que produz um trace
atravessando os dois.

---

## Estrutura do repositório

```
.
├── compose.yaml                  # sobe aplicação + stack inteira
├── app/
│   ├── Dockerfile
│   ├── requirements.txt
│   ├── obs.py                    # instrumentação dos 3 pilares (compartilhada)
│   ├── storefront.py             # serviço de vitrine
│   └── catalog.py                # serviço de catálogo
├── alloy/config.alloy            # coleta de logs + recepção de traces
├── prometheus/prometheus.yml     # alvos de scrape
├── tempo/tempo.yaml              # backend de traces
├── loki/loki.yaml                # backend de logs
├── grafana/
│   ├── provisioning/
│   │   ├── datasources/          # Prometheus, Loki e Tempo + correlação
│   │   └── dashboards/           # provider do dashboard
│   └── dashboards/red.json       # painel RED + logs
├── evidencias/                   # screenshots da execução
│   ├── 01-docker-compose-ps.png  # os 8 serviços de pé
│   ├── 02-metricas-grafana.png   # painel RED
│   ├── 03-logs-grafana.png       # logs no Loki
│   ├── 04-traces-grafana.png     # trace atravessando os dois serviços
│   └── 05-correlacao-log-trace.png
├── .gitattributes                # força LF: os configs rodam dentro de containers Linux
├── DOCUMENTO.md                  # explicação da stack (entrega obrigatória)
└── README.md
```

---

## Verificando que está tudo de pé

```bash
docker compose ps
```

Todos os serviços devem aparecer como `running`. `storefront`, `catalog`,
`loki`, `tempo`, `prometheus` e `grafana` têm healthcheck e aparecem como
`healthy` — o Grafana, inclusive, só inicia depois que os três backends
respondem, então não há aquela janela em que o dashboard abre com datasource
fora do ar.

Para conferir que o Prometheus está coletando:
<http://localhost:9090/targets> — os jobs `storefront` e `catalog` devem estar
`UP`.

Para conferir que o Alloy está coletando e exportando:
<http://localhost:12345/graph> — os componentes `loki.source.docker` e
`otelcol.exporter.otlp` devem estar saudáveis.

### Teste feito antes da entrega

Para garantir que o repositório é autossuficiente, clonamos este repositório
numa pasta limpa, sem nenhum volume ou imagem reaproveitada, e subimos a stack
do zero. Resultado:

- os 8 serviços `Up`, com `storefront` e `catalog` `healthy`;
- os 4 targets do Prometheus `up`, com `http_requests_total` nos dois serviços;
- Loki com os labels `storefront` e `catalog`, e `trace_id` nas linhas;
- Tempo com os dois serviços e o trace de `POST /pedidos`;
- Grafana com os 3 datasources e o dashboard provisionados.

Ou seja: `docker compose up` a partir de um clone limpo é suficiente, sem
nenhum passo manual.

---

## Se alguma porta já estiver ocupada

As portas do host têm default no padrão esperado (Grafana 3000, aplicação 8080,
Prometheus 9090, Loki 3100, Tempo 3200, Alloy 12345). Se alguma já estiver em
uso na máquina, dá para trocar **na hora de subir, sem editar nenhum arquivo**:

```bash
GRAFANA_PORT=3001 docker compose up
```

As variáveis disponíveis são `GRAFANA_PORT`, `STOREFRONT_PORT`,
`PROMETHEUS_PORT`, `LOKI_PORT`, `TEMPO_PORT` e `ALLOY_PORT`.

---

## Encerrando

```bash
docker compose down
```

Para apagar também os dados guardados (volumes de Loki, Tempo, Prometheus e
Grafana):

```bash
docker compose down -v
```
