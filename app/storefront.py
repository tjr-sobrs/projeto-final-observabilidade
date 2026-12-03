"""Servico de vitrine: e a porta de entrada, exposta em http://localhost:8080.

Nao tem dados proprios; tudo que responde vem do catalog. E essa chamada
HTTP de saida que carrega o contexto do trace para o segundo servico.
"""

import asyncio
import os
import random

import httpx
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from obs import log, setup_observability, tracer

CATALOG_URL = os.getenv("CATALOG_URL", "http://catalog:8000")

app = FastAPI(title="storefront")
setup_observability(app)

client = httpx.AsyncClient(base_url=CATALOG_URL, timeout=5.0)


@app.on_event("shutdown")
async def fechar_client() -> None:
    await client.aclose()


@app.get("/")
def raiz() -> dict:
    return {
        "servico": "storefront",
        "rotas": ["/produtos", "/produtos/{id}", "/pedidos", "/erro", "/metrics"],
    }


@app.get("/produtos")
async def listar() -> dict:
    resposta = await client.get("/catalogo/produtos")
    resposta.raise_for_status()
    return resposta.json()


@app.get("/produtos/{produto_id}")
async def detalhe(produto_id: int):
    resposta = await client.get(f"/catalogo/produtos/{produto_id}")

    if resposta.status_code == 404:
        return JSONResponse(status_code=404, content={"detail": "produto nao encontrado"})

    resposta.raise_for_status()
    return resposta.json()


@app.post("/pedidos")
async def criar_pedido(produto_id: int = 1, quantidade: int = 1):
    """Fluxo mais longo: valida, reserva no catalog e "cobra" o pagamento.

    Cada etapa vira um span filho, entao no Tempo da para ver qual delas
    dominou a duracao do pedido.
    """
    with tracer.start_as_current_span("pedido.processar") as span:
        span.set_attribute("pedido.produto_id", produto_id)
        span.set_attribute("pedido.quantidade", quantidade)

        reserva = await client.post(
            f"/catalogo/produtos/{produto_id}/reserva",
            params={"quantidade": quantidade},
        )

        if reserva.status_code == 409:
            span.add_event("pedido.recusado", {"motivo": "estoque insuficiente"})
            return JSONResponse(status_code=409, content={"detail": "estoque insuficiente"})

        if reserva.status_code == 404:
            return JSONResponse(status_code=404, content={"detail": "produto nao encontrado"})

        reserva.raise_for_status()

        with tracer.start_as_current_span("pagamento.autorizar") as pagamento:
            # O gateway de pagamento e o ponto lento e instavel do fluxo: e
            # deliberado, para o painel RED e o Tempo terem o que mostrar.
            latencia = random.uniform(0.05, 0.6)
            pagamento.set_attribute("pagamento.gateway", "simulado")
            await asyncio.sleep(latencia)

            if random.random() < 0.08:
                pagamento.add_event("pagamento.recusado")
                log.error(
                    "pagamento recusado para o produto %s", produto_id,
                    extra={"extra_fields": {"produto_id": produto_id}},
                )
                raise HTTPException(status_code=402, detail="pagamento recusado")

        span.add_event("pedido.confirmado")
        log.info(
            "pedido confirmado",
            extra={"extra_fields": {"produto_id": produto_id, "quantidade": quantidade}},
        )

        return {"status": "confirmado", "produto_id": produto_id, "quantidade": quantidade}


@app.get("/erro")
def erro():
    """Rota que falha de proposito, para existir taxa de erro no painel."""
    log.error("falha simulada na rota /erro")
    raise HTTPException(status_code=500, detail="falha simulada")
