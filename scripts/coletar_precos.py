
import json
import re
import time
import unicodedata
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation

import requests
from bs4 import BeautifulSoup


ARQUIVO = Path("dados/precos.json")

FONTES = {
    "atacadao": {
        "nome": "Atacadão Pelotas II - Fernando Osório",
        "url": "https://www.atacadao.com.br/loja/pelotas-dois"
    },
    "nicolini": {
        "nome": "Nicolini Pelotas",
        "url": "https://pelotas.supernicolini.com.br",
        "api": "https://pelotas.supernicolini.com.br/wp-json/wc/store/v1/products"
    }
}

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    "Accept-Language": "pt-BR,pt;q=0.9",
    "Accept": "text/html,application/json,*/*"
}

SESSAO = requests.Session()
SESSAO.headers.update(HEADERS)


# =====================================
# FUNÇÕES AUXILIARES
# =====================================

def normalizar(texto):
    texto = unicodedata.normalize("NFKD", texto)
    texto = texto.encode("ascii", "ignore").decode()
    texto = texto.lower()

    texto = re.sub(
        r"(\d+)\s*(kg|g|ml|l)\b",
        r"\1 \2",
        texto
    )

    return re.sub(r"[^a-z0-9]+", " ", texto).strip()


def requisicao(url, parametros=None):
    ultimo_erro = None

    for tentativa in range(4):
        try:
            resposta = SESSAO.get(
                url,
                params=parametros,
                timeout=45
            )

            resposta.raise_for_status()
            return resposta

        except requests.RequestException as erro:
            ultimo_erro = erro

            # Não repetir erros definitivos de endereço/permissão.
            if (
                isinstance(erro, requests.HTTPError)
                and erro.response is not None
                and erro.response.status_code < 500
                and erro.response.status_code != 429
            ):
                raise

            if tentativa < 3:
                espera = 2 ** tentativa

                print(
                    f"Falha na requisição. "
                    f"Tentativa {tentativa + 2}/4 "
                    f"em {espera}s..."
                )

                time.sleep(espera)

    raise RuntimeError(
        f"Falha após 4 tentativas: {ultimo_erro}"
    )


def valor_monetario(texto):
    try:
        valor = Decimal(
            texto.replace(".", "").replace(",", ".")
        )
        return float(valor)

    except (InvalidOperation, ValueError):
        return None


def novo_produto(nome, preco, loja, origem, url, hoje):
    return {
        "name": nome.strip(),
        "price": preco,
        "store": loja,
        "validFrom": hoje,
        "validUntil": hoje,
        "source": url,
        "origin": origem,
        "priceType": "unitario"
    }


# =====================================
# NICOLINI - CATÁLOGO COMPLETO
# =====================================

def coletar_nicolini(hoje):
    fonte = FONTES["nicolini"]
    encontrados = {}

    pagina = 1
    total_paginas = None

    while True:

        print(f"Consultando Nicolini página {pagina}...")

        resposta = requisicao(
            fonte["api"],
            {
                "page": pagina,
                "per_page": 100
            }
        )

        produtos = resposta.json()

        if not isinstance(produtos, list):
            raise RuntimeError(
                "API do Nicolini retornou dados inválidos."
            )

        if not produtos:
            break

        if total_paginas is None:
            cabecalho = resposta.headers.get(
                "X-WP-TotalPages"
            )

            if cabecalho:
                total_paginas = int(cabecalho)

        for produto in produtos:

            nome = produto.get("name", "").strip()
            precos = produto.get("prices", {})

            if not nome or not produto.get(
                "is_in_stock", True
            ):
                continue

            bruto = precos.get("price")

            if bruto is None:
                continue

            casas = int(
                precos.get("currency_minor_unit", 2)
            )

            preco = int(bruto) / (10 ** casas)

            if preco <= 0:
                continue

            identificador = produto.get(
                "id",
                normalizar(nome)
            )

            encontrados[str(identificador)] = novo_produto(
                nome,
                preco,
                fonte["nome"],
                "catalogo_nicolini",
                produto.get("permalink", fonte["url"]),
                hoje
            )

        print(
            f"Nicolini página {pagina}: "
            f"{len(encontrados)} produtos acumulados."
        )

        if total_paginas and pagina >= total_paginas:
            break

        if not total_paginas and len(produtos) < 100:
            break

        pagina += 1

        if pagina > 2000:
            raise RuntimeError(
                "Limite de páginas do Nicolini atingido."
            )

        time.sleep(0.5)

    if not encontrados:
        raise RuntimeError(
            "Nenhum produto confirmado no Nicolini."
        )

    return list(encontrados.values())


# =====================================
# ATACADÃO - EXTRAÇÃO DOS PRODUTOS
# =====================================

def extrair_produtos_atacadao(soup):

    produtos = []
    vistos = set()

    for titulo in soup.find_all(["h2", "h3", "h4"]):

        nome = titulo.get_text(" ", strip=True)

        if not nome or len(nome) < 5:
            continue

        elemento = titulo.parent
        bloco = None

        for _ in range(7):

            if elemento is None:
                break

            texto = elemento.get_text(" ", strip=True)

            precos = re.findall(
                r"R\$\s*([\d.]+,\d{2})",
                texto
            )

            titulos = elemento.find_all(
                ["h2", "h3", "h4"]
            )

            if precos and len(titulos) <= 1:
                bloco = elemento
                break

            elemento = elemento.parent

        if bloco is None:
            continue

        texto = bloco.get_text(" ", strip=True)

        # Ignorar ofertas condicionadas a quantidade,
        # cartão, aplicativo ou clube.

        if re.search(
            r"atacado|a partir de|compre.*leve|"
            r"cartão|aplicativo|clube|leve.*pague",
            texto,
            re.I
        ):
            continue

        precos = re.findall(
            r"R\$\s*([\d.]+,\d{2})",
            texto
        )

        if len(precos) != 1:
            continue

        preco = valor_monetario(precos[0])

        if not preco or preco <= 0:
            continue

        chave = normalizar(nome)

        if chave in vistos:
            continue

        vistos.add(chave)

        produtos.append((nome, preco))

    return produtos


# =====================================
# ATACADÃO - CATÁLOGO
# =====================================

def coletar_atacadao(hoje):

    fonte = FONTES["atacadao"]
    encontrados = {}
    assinaturas = set()

    for pagina in range(1, 201):

        print(
            f"Consultando Atacadão página {pagina}..."
        )

        if pagina == 1:
            resposta = requisicao(fonte["url"])
        else:
            resposta = requisicao(
                fonte["url"],
                {"page": pagina}
            )

        soup = BeautifulSoup(
            resposta.text,
            "html.parser"
        )

        produtos = extrair_produtos_atacadao(soup)

        if not produtos:

            if encontrados:
                print(
                    "Fim das páginas do Atacadão."
                )
                break

            raise RuntimeError(
                "Nenhum produto identificado na primeira "
                "página do Atacadão. Verifique se o site "
                "alterou sua estrutura ou exige JavaScript."
            )

        assinatura = tuple(sorted(
            normalizar(nome)
            for nome, preco in produtos
        ))

        if assinatura in assinaturas:
            print(
                "Página repetida. Encerrando coleta."
            )
            break

        assinaturas.add(assinatura)

        for nome, preco in produtos:

            chave = normalizar(nome)

            encontrados[chave] = novo_produto(
                nome,
                preco,
                fonte["nome"],
                "catalogo_atacadao",
                fonte["url"],
                hoje
            )

        print(
            f"Atacadão página {pagina}: "
            f"{len(produtos)} produtos encontrados. "
            f"Total acumulado: {len(encontrados)}"
        )

        time.sleep(0.5)

    if not encontrados:
        raise RuntimeError(
            "Coleta do Atacadão não encontrou produtos."
        )

    print(
        f"Atacadão finalizado: "
        f"{len(encontrados)} produtos."
    )

    return list(encontrados.values())


# =====================================
# COMPARAÇÃO DE PREÇOS
# =====================================

def oferta_valida(oferta, hoje):

    try:
        preco = float(oferta.get("price", 0))

        if preco <= 0:
            return False

        inicio = oferta.get("validFrom")
        fim = oferta.get("validUntil")

        if inicio and hoje < inicio:
            return False

        if fim and hoje > fim:
            return False

        return True

    except (ValueError, TypeError):
        return False


def comparar_precos(ofertas, hoje):

    melhores = {}

    for oferta in ofertas:

        if not oferta_valida(oferta, hoje):
            continue

        if oferta.get("priceType") == "atacado":
            continue

        nome = oferta.get("name")

        if not nome:
            continue

        chave = normalizar(nome)

        if (
            chave not in melhores
            or float(oferta["price"])
            < float(melhores[chave]["price"])
        ):
            melhores[chave] = oferta

    return sorted(
        melhores.values(),
        key=lambda oferta: normalizar(
            oferta["name"]
        )
    )


# =====================================
# ATUALIZAÇÃO PRINCIPAL
# =====================================

def atualizar():

    if not ARQUIVO.exists():
        raise RuntimeError(
            f"Arquivo de preços não encontrado: {ARQUIVO}"
        )

    banco = json.loads(
        ARQUIVO.read_text(encoding="utf-8")
    )

    if not isinstance(banco.get("offers"), list):
        raise RuntimeError(
            "Banco de preços inválido."
        )

    hoje = datetime.now(
        ZoneInfo("America/Sao_Paulo")
    ).date().isoformat()

    ofertas = banco["offers"]

    coletores = [
        (
            "Atacadão",
            "catalogo_atacadao",
            coletar_atacadao
        ),
        (
            "Nicolini",
            "catalogo_nicolini",
            coletar_nicolini
        )
    ]

    relatorio = {}
    sucessos = 0

    for nome, origem, coletor in coletores:

        try:

            print(
                f"\nIniciando coleta: {nome}"
            )

            novas = coletor(hoje)

            if not novas:
                raise RuntimeError(
                    "Coleta vazia."
                )

            # Só substitui os preços antigos
            # depois de confirmar a nova coleta.

            ofertas = [
                oferta for oferta in ofertas
                if oferta.get("origin") != origem
            ]

            ofertas.extend(novas)

            sucessos += 1

            relatorio[nome] = {
                "status": "sucesso",
                "produtos": len(novas)
            }

            print(
                f"{nome}: {len(novas)} produtos atualizados."
            )

        except Exception as erro:

            relatorio[nome] = {
                "status": "erro",
                "mensagem": str(erro)
            }

            print(
                f"ERRO {nome}: {erro}"
            )

    # Se nenhum mercado funcionar, não salvar nada.

    if sucessos == 0:
        raise RuntimeError(
            "Nenhuma fonte atualizada. "
            "Banco anterior preservado."
        )

    melhores = comparar_precos(
        ofertas,
        hoje
    )

    banco["offers"] = ofertas
    banco["bestOffers"] = melhores
    banco["lastUpdate"] = hoje

    # Salvar primeiro em arquivo temporário
    # para reduzir o risco de corromper o banco.

    temporario = ARQUIVO.with_suffix(".tmp")

    temporario.write_text(
        json.dumps(
            banco,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    temporario.replace(ARQUIVO)

    print("\n========== RESULTADO ==========")

    for nome, resultado in relatorio.items():
        print(f"{nome}: {resultado}")

    print(
        f"Total de ofertas: {len(ofertas)}"
    )

    print(
        f"Menores preços válidos: {len(melhores)}"
    )

    print(
        f"Mercados atualizados: {sucessos}/2"
    )

    print("================================")


if __name__ == "__main__":
    atualizar()
