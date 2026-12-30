
import json
import re
import time
import urllib.request
import urllib.parse
import unicodedata
from datetime import datetime
from zoneinfo import ZoneInfo
from pathlib import Path

ARQUIVO = Path("dados/precos.json")

# Fontes compatíveis com a API pública WooCommerce.
FONTES = [
    {
        "nome": "Nicolini Pelotas",
        "url": "https://pelotas.supernicolini.com.br",
        "api": "https://pelotas.supernicolini.com.br/wp-json/wc/store/v1/products"
    }
]

# Apelidos para produtos escritos de forma diferente no site.
APELIDOS = {
    "arroz recanto tipo 1 5 kg": [
        "arroz recanto t1 5 kg"
    ],
    "arroz tordilho branco tipo 1 2 kg": [
        "arroz tordilho bco t1 2 kg"
    ],
    "farinha de trigo gardenia 1 kg": [
        "farinha trigo gardenia 1 kg"
    ]
}


def normalizar(texto):
    texto = unicodedata.normalize("NFKD", texto)
    texto = texto.encode("ascii", "ignore").decode()
    texto = texto.lower()
    texto = re.sub(r"(\d+)\s*(kg|g|ml|l)\b", r"\1 \2", texto)
    texto = re.sub(r"[^a-z0-9]+", " ", texto)
    return texto.strip()


def consultar_json(url):
    requisicao = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 RanchoDoMes",
            "Accept": "application/json"
        }
    )

    with urllib.request.urlopen(requisicao, timeout=30) as resposta:
        return json.loads(resposta.read().decode("utf-8"))


def buscar_produto(fonte, nome):
    consulta = urllib.parse.urlencode({
        "search": nome,
        "per_page": 20
    })

    url = fonte["api"] + "?" + consulta

    produtos = consultar_json(url)

    nomes_aceitos = {normalizar(nome)}

    for apelido in APELIDOS.get(normalizar(nome), []):
        nomes_aceitos.add(normalizar(apelido))

    resultados = []

    for produto in produtos:
        nome_site = produto.get("name", "")

        # Comparação exata após normalização.
        # Evita confundir arroz 1 kg com arroz 5 kg.
        if normalizar(nome_site) not in nomes_aceitos:
            continue

        if not produto.get("is_in_stock", True):
            continue

        precos = produto.get("prices", {})
        preco_bruto = precos.get("price")

        if preco_bruto is None:
            continue

        casas = int(precos.get("currency_minor_unit", 2))
        preco = int(preco_bruto) / (10 ** casas)

        if preco <= 0:
            continue

        resultados.append({
            "preco": preco,
            "url": produto.get("permalink", "")
        })

    if not resultados:
        return None

    return min(resultados, key=lambda x: x["preco"])


def oferta_valida(oferta, hoje):
    inicio = oferta.get("validFrom", "")
    fim = oferta.get("validUntil", "")

    if inicio and hoje < inicio:
        return False

    if fim and hoje > fim:
        return False

    return float(oferta.get("price", 0)) > 0


def atualizar():
    banco = json.loads(ARQUIVO.read_text(encoding="utf-8"))

    hoje = datetime.now(
        ZoneInfo("America/Sao_Paulo")
    ).date().isoformat()

    ofertas = banco.get("offers", [])

    # Buscar todos os produtos diferentes do banco atual.
    nomes = sorted({
        oferta["name"]
        for oferta in ofertas
        if oferta.get("name")
    })

    atualizados = 0
    erros = []

    for fonte in FONTES:
        print(f"Consultando {fonte['nome']}...")

        for nome in nomes:
            try:
                resultado = buscar_produto(fonte, nome)

                if not resultado:
                    print(f"Não encontrado: {nome}")
                    continue

                # Remove somente o preço online anterior
                # do mesmo produto e da mesma loja.
                ofertas = [
                    oferta for oferta in ofertas
                    if not (
                        oferta.get("name") == nome
                        and oferta.get("store") == fonte["nome"]
                        and oferta.get("origin") == "coleta_online"
                    )
                ]

                ofertas.append({
                    "name": nome,
                    "price": resultado["preco"],
                    "store": fonte["nome"],
                    "validFrom": hoje,
                    "validUntil": hoje,
                    "source": resultado["url"],
                    "origin": "coleta_online"
                })

                atualizados += 1

                print(
                    f"{nome}: R$ {resultado['preco']:.2f}"
                )

                time.sleep(0.5)

            except Exception as erro:
                erros.append(f"{nome}: {erro}")
                print(f"Erro ao consultar {nome}: {erro}")

    # Calcula o menor preço válido de cada produto.
    melhores = {}

    for oferta in ofertas:
        if not oferta_valida(oferta, hoje):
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

    # Coloca primeiro o menor preço válido de cada produto.
    # Depois mantém todas as outras ofertas.
    prioridade = sorted(
        melhores.values(),
        key=lambda item: normalizar(item["name"])
    )

    ids_prioridade = {id(item) for item in prioridade}

    restantes = [
        item for item in ofertas
        if id(item) not in ids_prioridade
    ]

    banco["offers"] = prioridade + restantes

    # Campo adicional para consultas futuras no aplicativo.
    banco["bestOffers"] = prioridade
    banco["lastUpdate"] = hoje

    ARQUIVO.write_text(
        json.dumps(
            banco,
            ensure_ascii=False,
            indent=2
        ),
        encoding="utf-8"
    )

    print("-----------------------------")
    print(f"Produtos atualizados: {atualizados}")
    print(f"Menores preços: {len(prioridade)}")
    print(f"Erros: {len(erros)}")
    print("-----------------------------")

    for erro in erros:
        print(erro)

    if atualizados == 0:
        raise SystemExit(
            "Nenhum preço novo confirmado. "
            "Banco anterior preservado."
        )


if __name__ == "__main__":
    atualizar()
