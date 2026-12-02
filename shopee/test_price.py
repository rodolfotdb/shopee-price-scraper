"""A camada de preco: o que ela promete sem tocar a rede.

Cobre a normalizacao do registro (centavos -> moeda, rating, desconto), a
escada de fontes com `index`/`get_pc` injetados, e o contrato da Affiliate Open
API (falhar alto sem credencial, assinar como a API espera).
"""
import hashlib

import pytest

from shopee import affiliate, price


# ---- normalizacao -------------------------------------------------------------

def test_registro_do_feed_mantem_so_o_que_existe():
    it = {"id": 1, "price": 130.06, "price_before_discount": 220.5, "currency": "BRL",
          "stock": 177, "sold_count": 28509, "discount_percent": 41,
          "rating": {"average": 4.92}, "name": "Kit"}
    reg = price._registro(it, "feed:flash_sale")
    assert reg["price"] == 130.06 and reg["stock"] == 177 and reg["source"] == "feed:flash_sale"
    vazio = price._registro({"id": 2}, "feed:trending")
    assert vazio == {"source": "feed:trending"}          # nao inventa campo nulo


def test_get_pc_centavos_viram_moeda_e_derivam_desconto():
    item = {"price": 13006000, "price_before_discount": 22050000, "stock": 177,
            "sold": 28509, "name": "Kit",
            "item_rating": {"rating_star": 4.92, "rating_count": 17308}}
    reg = price._item_para_registro(item, "br", "get_pc")
    assert reg["price"] == 130.06
    assert reg["price_before_discount"] == 220.5
    assert reg["discount_percent"] == 41
    assert reg["rating"] == {"average": 4.92, "count": 17308}
    assert reg["currency"] == "BRL" and reg["source"] == "get_pc"


def test_get_pc_preco_ausente_nao_vira_registro():
    assert price._item_para_registro({"price": None}, "br", "get_pc") is None
    assert price._item_para_registro(None, "br", "get_pc") is None


# ---- escada de fontes ---------------------------------------------------------

@pytest.fixture
def sem_rede(monkeypatch):
    monkeypatch.setattr(price, "_por_get_pc", lambda *a: None)
    monkeypatch.setattr(price, "index", lambda *a, **k: {7: {"price": 9.9, "source": "feed:flash_sale"}})


def test_escada_cai_no_feed(sem_rede):
    achado = price.price_of("br", 1, 7)
    assert achado == {"price": 9.9, "source": "feed:flash_sale"}


def test_item_fora_do_feed_nao_inventa_preco(sem_rede):
    achado, motivo = price.price_of("br", 1, 8, motivo=True)
    assert achado["price"] is None and achado["source"] is None
    assert "get_pc" in motivo and "feed" in motivo


def test_get_pc_vencendo_a_escada(monkeypatch):
    monkeypatch.setattr(price, "_por_get_pc",
                        lambda *a: {"price": 1.5, "source": "get_pc"})
    assert price.price_of("br", 1, 2)["source"] == "get_pc"


def test_allow_restrito_pula_fontes(monkeypatch):
    chamou = []
    monkeypatch.setattr(price, "_por_get_pc", lambda *a: chamou.append("get_pc") or None)
    monkeypatch.setattr(price, "_por_browser", lambda *a: (None, "sem browser"))
    price.price_of("br", 1, 2, allow=("feed",))
    assert chamou == []


# ---- affiliate -----------------------------------------------------------------

def test_assinatura_segue_a_formula_da_api():
    esperado = hashlib.sha256('1231700000000{"query":"{a}"}segredo'.encode()).hexdigest()
    assert affiliate._assinatura(123, 1700000000, '{"query":"{a}"}', "segredo") == esperado


def test_sem_credencial_falha_alto(monkeypatch):
    monkeypatch.delenv("SHOPEE_AFFILIATE_APP_ID", raising=False)
    monkeypatch.delenv("SHOPEE_AFFILIATE_APP_SECRET", raising=False)
    with pytest.raises(affiliate.AffiliateNotConfigured):
        affiliate.offer("br", item_id=1)
    with pytest.raises(affiliate.AffiliateNotConfigured):
        affiliate.search("br", "capacete")


def test_erros_da_api_sao_publicos_e_nao_silenciosos():
    assert issubclass(affiliate.AffiliateError, RuntimeError)
    assert issubclass(affiliate.AffiliateNotConfigured, RuntimeError)
