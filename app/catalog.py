"""Servico de catalogo: dono dos dados de produto e do estoque.

E o servico "de tras". So o storefront fala com ele, e sempre por HTTP, para
que exista um trace atravessando dois servicos.
"""

import asyncio
import random
import time

from fastapi import FastAPI, HTTPException

from obs import log, setup_observability, tracer

app = FastAPI(title="catalog")
setup_observability(app)

ESTOQUE_INICIAL = {1: 40, 2: 25, 3: 0, 4: 30}

PRODUTOS = {
    1: {"id": 1, "nome": "Cafeteira Italiana", "preco": 189.90, "estoque": 40},
    2: {"id": 2, "nome": "Moedor Manual", "preco": 249.00, "estoque": 25},
    # Produto 3 nasce e permanece zerado: e a fonte estavel de 409 no painel.
    3: {"id": 3, "nome": "Balanca de Precisao", "preco": 159.50, "estoque": 0},
    4: {"id": 4, "nome": "Chaleira com Termometro", "preco": 329.00, "estoque": 30},
}

INTERVALO_REPOSICAO_S = 45


async def _repor_estoque() -> None:
    """Reabastece o estoque periodicamente.

    Sem isso o gerador de trafego esvazia o catalogo em menos de um minuto e,
    a partir dai, todo pedido falha com 409: o painel perde o caminho de
    sucesso e a taxa de erro deixa de significar qualquer coisa.
    """
    while True:
        await asyncio.sleep(INTERVALO_REPOSICAO_S)

        with tracer.start_as_current_span("estoque.reposicao") as span:
            reabastecidos = 0
            for produto_id, inicial in ESTOQUE_INICIAL.items():
                produto = PRODUTOS[produto_id]
                if produto["estoque"] < inicial:
                    produto["estoque"] = inicial
                    reabastecidos += 1

            span.set_attribute("reposicao.produtos", reabastecidos)
            log.info(
                "estoque reabastecido",
                extra={"extra_fields": {"produtos_repostos": reabastecidos}},
            )


@app.on_event("startup")
async def iniciar_reposicao() -> None:
    asyncio.create_task(_repor_estoque())


def _consulta_banco(operacao: str, registros: int) -> None:
    """Simula o custo de uma consulta ao banco, dentro de um span proprio.

    Span manual: e ele que mostra no Tempo quanto do tempo do request foi
    gasto "no banco" e nao na aplicacao.
    """
    with tracer.start_as_current_span("db.query") as span:
        span.set_attribute("db.system", "postgresql")
        span.set_attribute("db.operation", operacao)
        span.set_attribute("db.rows_affected", registros)
        time.sleep(random.uniform(0.005, 0.040))


@app.get("/catalogo/produtos")
def listar_produtos() -> dict:
    _consulta_banco("SELECT produtos", len(PRODUTOS))
    return {"produtos": list(PRODUTOS.values())}


@app.get("/catalogo/produtos/{produto_id}")
def obter_produto(produto_id: int) -> dict:
    _consulta_banco("SELECT produto", 1)

    produto = PRODUTOS.get(produto_id)
    if produto is None:
        log.warning("produto inexistente: %s", produto_id)
        raise HTTPException(status_code=404, detail="produto nao encontrado")

    return produto


@app.post("/catalogo/produtos/{produto_id}/reserva")
def reservar(produto_id: int, quantidade: int = 1) -> dict:
    span = tracer.start_span("reserva.validacao")
    span.set_attribute("produto.id", produto_id)
    span.set_attribute("reserva.quantidade", quantidade)

    try:
        produto = PRODUTOS.get(produto_id)
        if produto is None:
            raise HTTPException(status_code=404, detail="produto nao encontrado")

        if produto["estoque"] < quantidade:
            # Evento no span: marca o momento exato da falha de negocio, sem
            # precisar criar um span so para isso.
            span.add_event(
                "estoque.insuficiente",
                {"estoque.disponivel": produto["estoque"], "solicitado": quantidade},
            )
            log.warning(
                "estoque insuficiente para %s", produto["nome"],
                extra={"extra_fields": {"produto_id": produto_id}},
            )
            raise HTTPException(status_code=409, detail="estoque insuficiente")

        _consulta_banco("UPDATE estoque", 1)
        produto["estoque"] -= quantidade
        span.add_event("estoque.reservado", {"restante": produto["estoque"]})

        return {"produto_id": produto_id, "reservado": quantidade, "restante": produto["estoque"]}
    finally:
        span.end()
