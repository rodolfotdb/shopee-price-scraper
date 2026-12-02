"""Preco de um item do Shopee, com a fonte declarada.

O preco vive atras do gate anti-fraude (error 90309999) em `pdp/get_pc`. Nao
ha caminho livre garantido, entao aqui ha uma escada de fontes, da mais barata
para a mais cara, e a resposta sempre diz de onde o numero veio:

  get_pc   a XHR assinada, direto. Barata, mas responde 403 na maioria das
           chamadas de um visitante sem sessao: uma tentativa so, sem retry
           (insistir queima a reputacao do IP e nao melhora a taxa).
  feed     o item aparece no flash sale ou no daily discover, que sao abertos
           e ja trazem preco, estoque, vendidos e nota. Duas requisicoes por
           mercado, em cache de 5 min.
  browser  um browser real abre a pagina; o proprio JS dele assina a get_pc e
           a resposta e capturada. NAO esta no padrao: medido 0/3 no Shopee BR
           (chromium, chrome headful e perfil persistente caem todos em
           /verify/traffic/error). Fica como opt-in para quando houver perfil
           ja aquecido.

Para preco de item arbitrario e de forma confiavel nao ha caminho gratuito: a
superficie aberta cobre ~99 itens do daily discover + ~49 por sessao de flash
sale. O caminho estavel e a Affiliate Open API oficial (`shopee/affiliate.py`).

`price_of` devolve `source: None` quando nenhuma fonte tem o item — nunca um
preco inventado.

    from shopee.price import price_of, index
    price_of("br", 1512108548, 23698384152)     # {'price': ..., 'source': 'feed:trending'}
    price_of("br", 1, 2, allow=("browser",))    # forca o browser (caro, hoje falha)
    index("br")                                 # {item_id: registro}
"""
import time

from shopee import fetch, refs

CURRENCY_OF = dict(refs.CURRENCY_OF)

_CAMPOS = ("price", "price_before_discount", "discount_percent", "currency",
           "stock", "sold_count", "rating", "name")

_index_cache = {}          # country -> (expira_em, {item_id: registro})
INDEX_TTL = 300            # flash sale e daily discover mudam rapido


def _registro(it, fonte):
    out = {k: it.get(k) for k in _CAMPOS if it.get(k) is not None}
    out["source"] = fonte
    return out


def index(country="sg", ttl=INDEX_TTL):
    """{item_id: {preco...}} montado das superficies abertas que trazem preco."""
    agora = time.time()
    guardado = _index_cache.get(country)
    if guardado and guardado[0] > agora:
        return guardado[1]

    from shopee import api      # import tardio: api importa este modulo

    idx = {}
    for pagina in (1, 2):       # ~100 ofertas com preco, estoque e vendidos
        try:
            dados = api.deals_flash_sale(country=country, session=None,
                                         category=None, page=pagina)
        except Exception:
            break
        for it in dados.get("results") or []:
            if it.get("id") and it.get("price") is not None:
                idx[it["id"]] = _registro(it, "feed:flash_sale")
    try:                        # ~100 itens em alta, tambem com preco
        for it in api.products_trending(country=country).get("results") or []:
            if it.get("id") and it.get("price") is not None:
                idx.setdefault(it["id"], _registro(it, "feed:trending"))
    except Exception:
        pass

    _index_cache[country] = (agora + ttl, idx)
    return idx


def _item_para_registro(item, country, fonte):
    if not item or item.get("price") is None:
        return None
    nota = item.get("item_rating") or {}
    reg = {
        "price": item["price"] / 100000,
        "currency": CURRENCY_OF.get(country),
        "stock": item.get("stock"),
        "sold_count": item.get("sold"),
        "name": item.get("name"),
        "source": fonte,
    }
    antes = item.get("price_before_discount")
    if antes:
        reg["price_before_discount"] = antes / 100000
        if reg["price"] and antes > item["price"]:
            reg["discount_percent"] = round(100 - 100 * item["price"] / antes)
    if isinstance(nota, dict) and nota.get("rating_star"):
        reg["rating"] = {"average": nota["rating_star"], "count": nota.get("rating_count")}
    return reg


def _por_get_pc(country, shop_id, item_id):
    """Uma tentativa na XHR assinada, sem retry nem backoff.

    O `fetch._json` da casa repete 3x com backoff: para um 403 de gate isso
    custa ~12 s por item e nao muda a resposta, so queima o IP. Aqui e uma
    requisicao so, e o gate devolve None na hora.
    """
    try:
        resp = fetch._session(country).get(
            refs.site(country) + "/api/v4/pdp/get_pc",
            params={"item_id": item_id, "shop_id": shop_id, "detail_level": 0},
            headers=dict(fetch.API_HEADERS), timeout=20)
        if resp.status_code != 200:
            return None
        dados = resp.json()
    except Exception:
        return None
    item = ((dados or {}).get("data") or {}).get("item") or (dados or {}).get("item")
    return _item_para_registro(item, country, "get_pc")


def _por_browser(country, shop_id, item_id, timeout=45000):
    """Browser real: captura a resposta da get_pc que o proprio JS assina."""
    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            return None, "sem browser: pip install patchright && patchright install chromium"

    capturado = {}

    def ao_responder(resposta):
        if "pdp/get_pc" in resposta.url and "json" not in capturado:
            try:
                capturado["json"] = resposta.json()
            except Exception:
                pass

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True,
                                        args=["--disable-blink-features=AutomationControlled"])
            ctx = browser.new_context(locale="pt-BR", viewport={"width": 1366, "height": 900})
            page = ctx.new_page()
            page.on("response", ao_responder)
            page.goto(refs.product_link(country, shop_id, item_id),
                      wait_until="domcontentloaded", timeout=timeout)
            fim = time.time() + 20
            while not capturado.get("json") and time.time() < fim:
                page.wait_for_timeout(300)
            browser.close()
    except Exception as e:
        return None, f"browser falhou: {type(e).__name__}: {e}"

    item = ((capturado.get("json") or {}).get("data") or {}).get("item")
    reg = _item_para_registro(item, country, "browser")
    return (reg, None) if reg else (None, "browser abriu a pagina mas nao capturou get_pc com preco")


def price_of(country, shop_id, item_id, allow=("get_pc", "feed"), motivo=False):
    """Preco de um item. `allow` escolhe a escada; `motivo=True` explica a falha."""
    item_id, shop_id = int(item_id), int(shop_id)
    razoes = []

    if "get_pc" in allow:
        achado = _por_get_pc(country, shop_id, item_id)
        if achado:
            return (achado, None) if motivo else achado
        razoes.append("get_pc: gate 90309999")

    if "feed" in allow:
        idx = index(country)
        achado = idx.get(item_id)
        if achado:
            return (dict(achado), None) if motivo else dict(achado)
        razoes.append(f"feed: fora do flash sale/trending ({len(idx)} itens no indice)")

    if "browser" in allow:
        achado, razao = _por_browser(country, shop_id, item_id)
        if achado:
            return (achado, None) if motivo else achado
        razoes.append(razao)

    vazio = {"price": None, "currency": CURRENCY_OF.get(country), "source": None}
    return (vazio, "; ".join(razoes)) if motivo else vazio
