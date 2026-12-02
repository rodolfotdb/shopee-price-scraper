"""Affiliate Open API: preco e busca por termo de forma estavel e legal.

Esta e a unica superficie que devolve **item arbitrario** e **resultado de
busca por palavra-chave** sem corrida armamentista: e a API oficial do programa
de afiliados do Shopee, autenticada por appid/secret.

Credencial (uma vez so, gratuito):

  1. https://affiliate.shopee.com.br/  -> entrar com conta Shopee, virar afiliado
  2. "Open API" no painel -> gerar App ID e App Secret
  3. exportar SHOPEE_AFFILIATE_APP_ID e SHOPEE_AFFILIATE_APP_SECRET

Formato do header (confirmado por erro diferencial no endpoint de producao:
com appid fake a API aceita o formato e recusa so o acesso, erro 10035):

    Authorization: SHA256 Credential=<appid>, Timestamp=<unix int>, Signature=<hex>

    Signature = sha256(appid + timestamp + payload_json + secret)

    from shopee.affiliate import offer, search
    offer("br", item_id=23698384152, shop_id=1512108548)   # {"price": ...}
    search("br", "capacete", limit=20)                     # [{"price": ...}, ...]

Sem credencial configurada, as duas levantam `AffiliateNotConfigured` — nada
falha em silencio.
"""
import hashlib
import json
import os
import time
import urllib.error
import urllib.request

from shopee import refs

URL_DE = {
    "br": "https://open-api.affiliate.shopee.com.br/graphql",
    # a API de afiliados so existe por mercado; os demais usam o host do pais
    "sg": "https://open-api.affiliate.shopee.sg/graphql",
    "my": "https://open-api.affiliate.shopee.com.my/graphql",
    "th": "https://open-api.affiliate.shopee.co.th/graphql",
    "vn": "https://open-api.affiliate.shopee.vn/graphql",
    "ph": "https://open-api.affiliate.shopee.ph/graphql",
    "id": "https://open-api.affiliate.shopee.co.id/graphql",
    "tw": "https://open-api.affiliate.shopee.tw/graphql",
    "mx": "https://open-api.affiliate.shopee.com.mx/graphql",
}

# Os campos do productOfferV2. Mantenha esta string em sintonia com os docs do
# painel: se um campo nao existir no seu mercado, o GraphQL responde
# "Cannot query field" e basta apagar a linha.
_CAMPOS = """
      nodes {
        itemId
        shopId
        productName
        price
        priceMin
        priceMax
        priceDiscountRate
        sales
        ratingStar
        imageUrl
        productLink
        offerLink
        shopName
      }"""

_QUERY_ITEM = "{ productOfferV2(%s) { %s } }" % ("itemId: %d", _CAMPOS)
_QUERY_BUSCA = "{ productOfferV2(%s) { %s } }" % (
    'keyword: "%s", limit: %d, page: %d', _CAMPOS)


class AffiliateNotConfigured(RuntimeError):
    pass


class AffiliateError(RuntimeError):
    pass


def _credenciais():
    appid = os.environ.get("SHOPEE_AFFILIATE_APP_ID")
    secret = os.environ.get("SHOPEE_AFFILIATE_APP_SECRET")
    if not appid or not secret:
        raise AffiliateNotConfigured(
            "defina SHOPEE_AFFILIATE_APP_ID e SHOPEE_AFFILIATE_APP_SECRET "
            "(painel de afiliados -> Open API). Sem isso nao ha preco de item "
            "arbitrario: as superficies abertas cobrem so os feeds.")
    return appid, secret


def _assinatura(appid, timestamp, payload, secret):
    return hashlib.sha256(
        (str(appid) + str(timestamp) + payload + secret).encode()).hexdigest()


def graphql(country, query, timeout=25):
    """POST assinado. Devolve o dict `data` ou levanta AffiliateError."""
    appid, secret = _credenciais()
    url = URL_DE.get(country) or URL_DE[refs.DEFAULT_MARKET]
    payload = json.dumps({"query": query}, separators=(",", ":"), ensure_ascii=False)
    ts = int(time.time())
    header = (f"SHA256 Credential={appid}, Timestamp={ts}, "
              f"Signature={_assinatura(appid, ts, payload, secret)}")
    req = urllib.request.Request(
        url, data=payload.encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": header})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            corpo = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raise AffiliateError(f"http {e.code}: {(e.read() or b'')[:200]!r}") from None
    except Exception as e:
        raise AffiliateError(f"{type(e).__name__}: {e}") from None
    if corpo.get("errors"):
        erro = corpo["errors"][0]
        codigo = (erro.get("extensions") or {}).get("code")
        dica = {
            10020: "header malformado: confira appid/secret",
            10035: "sua conta ainda nao tem acesso ao Open API: conclua o cadastro de afiliado",
            10030: "assinatura invalida: confira o secret",
        }.get(codigo, "")
        raise AffiliateError(f"error {codigo}: {erro.get('message')} {dica}".strip())
    return corpo.get("data") or {}


def _oferta(no, country):
    if not no:
        return None
    preco = no.get("price")
    return {
        "id": no.get("itemId"),
        "shop_id": no.get("shopId"),
        "name": no.get("productName") or no.get("shopName"),
        "price": (preco / 100000) if isinstance(preco, (int, float)) else preco,
        "price_before_discount": ((no["priceMax"] / 100000)
                                  if isinstance(no.get("priceMax"), (int, float)) else None),
        "currency": refs.CURRENCY_OF.get(country),
        "sold_count": no.get("sales"),
        "rating": ({"average": no.get("ratingStar")} if no.get("ratingStar") else None),
        "image": no.get("imageUrl"),
        "link": no.get("productLink") or no.get("offerLink"),
        "source": "affiliate",
    }


def offer(country, item_id, shop_id=None):
    """Preco de um item arbitrario. None quando o item nao esta no programa."""
    query = "{ productOfferV2(itemId: %d%s) { %s } }" % (
        int(item_id), (f", shopId: {int(shop_id)}" if shop_id else ""), _CAMPOS)
    nos = (graphql(country, query).get("productOfferV2") or {}).get("nodes") or []
    return _oferta(nos[0], country) if nos else None


def search(country, keyword, limit=20, page=1):
    """Busca por termo com preco — o que o scraper aberto nao faz."""
    query = "{ productOfferV2(keyword: %s, limit: %d, page: %d) { %s } }" % (
        json.dumps(keyword, ensure_ascii=False), int(limit), int(page), _CAMPOS)
    nos = (graphql(country, query).get("productOfferV2") or {}).get("nodes") or []
    return [o for o in (_oferta(n, country) for n in nos) if o]
