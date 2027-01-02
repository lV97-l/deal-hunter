from __future__ import annotations

from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.models import ApiMappingConfig, CategoryConfig, SelectorsConfig, SiteConfig
from scrapers.api_scraper import ApiScraper, extract_path
from scrapers.base import generate_external_id, parse_turkish_price
from scrapers.generic_html import GenericHtmlScraper


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("42.999,90 TL", Decimal("42999.90")),
        ("1.250 TL", Decimal("1250")),
        ("899,50 ₺", Decimal("899.50")),
        ("1299.99", Decimal("1299.99")),
        (42999.9, Decimal("42999.9")),
        (1500, Decimal("1500")),
        ("1.234.567,89 TL", Decimal("1234567.89")),
        ("0,99 ₺", Decimal("0.99")),
        ("12 499,00 TL", Decimal("12499.00")),
        ("1,299.99 USD", Decimal("1299.99")),
        ("2899.99 1449.99 %50", Decimal("2899.99")),
        ("5.299,99 2.649,99 TL", Decimal("5299.99")),
        ("-100 TL", None),
        ("", None),
        ("Fiyat Sorunuz", None),
        (None, None),
        (True, None),
        (float("nan"), None),
        (float("inf"), None),
    ],
)
def test_parse_turkish_price_edge_cases(raw, expected) -> None:
    assert parse_turkish_price(raw) == expected


def test_generate_external_id() -> None:
    assert generate_external_id("itopya", "https://itopya.com/p/1", "12345") == "12345"
    id1 = generate_external_id("vatan", "https://www.vatanbilgisayar.com/gpu/?b=2&a=1#top")
    id2 = generate_external_id("vatan", "https://www.vatanbilgisayar.com/gpu?a=1&b=2")
    assert id1 == id2
    assert len(id1) == 20


def test_generic_html_scraper_vatan_and_itopya_style() -> None:
    vatan_site = SiteConfig(
        name="vatanbilgisayar",
        base_url="https://www.vatanbilgisayar.com",
        selectors=SelectorsConfig(
            item=".product-list.product-list--list-page",
            title="h3",
            price=".product-list__price",
            old_price=".product-list__current-price",
            url="a.product-list-link",
            image=".product-list__image-safe img.lazyimg",
            stock=".wrapper-condition",
            badge=".prd-badge",
        ),
    )
    cat = CategoryConfig(name="Ekran Kartları", url="https://www.vatanbilgisayar.com/ekran-kartlari/")

    vatan_html = """
    <html><body>
      <div class="product-list product-list--list-page">
        <a class="product-list-link" href="/asus-rtx-4070-super.html">
          <div class="product-list__image-safe">
            <img class="lazyimg" src="data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yw=" data-src="/upload/rtx4070.jpg" />
          </div>
          <span class="prd-badge">Web'e Özel</span>
          <h3>ASUS GeForce RTX 4070 SUPER 12GB</h3>
          <span class="product-list__current-price">34.999,00 TL</span>
          <span class="product-list__price">29.499,90 TL</span>
          <div class="wrapper-condition">Hızlı Teslimat</div>
        </a>
      </div>
      <div class="product-list product-list--list-page">
        <a class="product-list-link" href="/msi-rtx-4080.html">
          <div class="product-list__image-safe">
            <img class="lazyimg" data-original="https://cdn.vatanbilgisayar.com/rtx4080.jpg" />
          </div>
          <h3>MSI RTX 4080 SUPER</h3>
          <span class="product-list__price">49.999 TL</span>
          <div class="wrapper-condition">TÜKENDİ</div>
        </a>
      </div>
    </body></html>
    """

    scraper = GenericHtmlScraper(vatan_site)
    products = scraper.parse_html(vatan_html, cat)

    assert len(products) == 2
    p1, p2 = products
    assert p1.title == "ASUS GeForce RTX 4070 SUPER 12GB"
    assert p1.price == Decimal("29499.90")
    assert p1.old_price == Decimal("34999.00")
    assert p1.url == "https://www.vatanbilgisayar.com/asus-rtx-4070-super.html"
    assert p1.image_url == "https://www.vatanbilgisayar.com/upload/rtx4070.jpg"
    assert p1.in_stock is True
    assert p1.badges == ["Web'e Özel"]

    assert p2.price == Decimal("49999")
    assert p2.in_stock is False
    assert p2.image_url == "https://cdn.vatanbilgisayar.com/rtx4080.jpg"


def test_generic_html_scraper_gaminggentr_woocommerce_style() -> None:
    site = SiteConfig(
        name="gaminggentr",
        base_url="https://www.gaming.gen.tr",
        selectors=SelectorsConfig(
            item="li.product",
            title="h2.woocommerce-loop-product__title",
            price=".price ins .woocommerce-Price-amount bdi, .price > .woocommerce-Price-amount bdi",
            old_price=".price del .woocommerce-Price-amount bdi",
            url="a.woocommerce-LoopProduct-link",
            image="img.attachment-woocommerce_thumbnail",
            stock=".out-of-stock, .stock",
            badge=".onsale",
        ),
    )
    cat = CategoryConfig(name="Ekran Kartı", url="https://www.gaming.gen.tr/kategori/ekran-karti/")

    html = """
    <ul class="products">
      <li class="product">
        <a class="woocommerce-LoopProduct-link" href="/urun/galax-rtx-4070/">
          <span class="onsale">İndirim!</span>
          <img class="attachment-woocommerce_thumbnail" src="/wp-content/uploads/galax.webp" />
          <h2 class="woocommerce-loop-product__title">GALAX RTX 4070 1-Click OC</h2>
          <span class="price">
            <del><span class="woocommerce-Price-amount"><bdi>27.999,00&nbsp;₺</bdi></span></del>
            <ins><span class="woocommerce-Price-amount"><bdi>23.499,00&nbsp;₺</bdi></span></ins>
          </span>
        </a>
      </li>
    </ul>
    """

    products = GenericHtmlScraper(site).parse_html(html, cat)
    assert len(products) == 1
    p = products[0]
    assert p.price == Decimal("23499.00")
    assert p.old_price == Decimal("27999.00")
    assert p.url == "https://www.gaming.gen.tr/urun/galax-rtx-4070/"
    assert p.badges == ["İndirim!"]
    assert p.in_stock is True


def test_api_scraper_extract_path_and_parse_payload() -> None:
    data = {"data": {"items": [{"images": [{"url": "https://cdn.ex/1.png"}]}]}}
    assert extract_path(data, "data.items.0.images.0.url") == "https://cdn.ex/1.png"
    assert extract_path(data, "data.items.99.images") is None

    site = SiteConfig(
        name="api_store",
        type="api",
        base_url="https://api.example.com",
        api_mapping=ApiMappingConfig(
            items_path="data.products",
            id="sku",
            title="name",
            price="pricing.salePrice",
            old_price="pricing.listPrice",
            url="slug",
            url_prefix="https://www.example.com/p/",
            image="media.images.0.url",
            in_stock="inventory.inStock",
            badges="promotions.tags",
        ),
    )
    cat = CategoryConfig(name="Deals", url="https://api.example.com/v1/deals")

    payload = {
        "data": {
            "products": [
                {
                    "sku": "SKU-9001",
                    "name": "AMD Ryzen 7 7800X3D",
                    "pricing": {"salePrice": "14.499,50 TL", "listPrice": 17999.0},
                    "slug": "ryzen-7-7800x3d",
                    "media": {"images": [{"url": "/img/7800x3d.jpg"}]},
                    "inventory": {"inStock": True},
                    "promotions": {"tags": [{"name": "Web'e Özel"}, "Fırsat"]},
                },
                {
                    "sku": "SKU-9002",
                    "name": "Stoksuz Ürün",
                    "pricing": {"salePrice": 5000},
                    "slug": "stoksuz",
                    "inventory": {"inStock": "Stokta Yok"},
                    "promotions": {"tags": []},
                },
            ]
        }
    }

    products = ApiScraper(site).parse_payload(payload, cat)
    assert len(products) == 2
    p1, p2 = products
    assert p1.external_id == "SKU-9001"
    assert p1.price == Decimal("14499.50")
    assert p1.old_price == Decimal("17999.0")
    assert p1.url == "https://www.example.com/p/ryzen-7-7800x3d"
    assert p1.image_url == "https://api.example.com/img/7800x3d.jpg"
    assert p1.in_stock is True
    assert p1.badges == ["Web'e Özel", "Fırsat"]

    assert p2.in_stock is False


@pytest.mark.asyncio
async def test_playwright_fallback_triggered_on_403_and_cloudflare() -> None:
    site = SiteConfig(
        name="cf_site",
        base_url="https://cf.example.com",
        playwright_fallback=True,
    )
    scraper = GenericHtmlScraper(site, max_retries=1, delay_range=(0.0, 0.0))

    # Case 1: HTTP 403 -> triggers _fetch_with_playwright
    resp_403 = MagicMock(status_code=403, text="Forbidden")
    mock_session = MagicMock()
    mock_session.get = AsyncMock(return_value=resp_403)
    scraper._session = mock_session
    scraper._fetch_with_playwright = AsyncMock(return_value="<html>playwright ok</html>")

    html = await scraper.fetch_text("https://cf.example.com/deals")
    assert html == "<html>playwright ok</html>"
    scraper._fetch_with_playwright.assert_awaited_once()

    # Case 2: HTTP 200 with Cloudflare "Just a moment" challenge body -> triggers _fetch_with_playwright
    resp_cf = MagicMock(status_code=200, text="<html><title>Just a moment...</title></html>")
    mock_session.get = AsyncMock(return_value=resp_cf)
    scraper._fetch_with_playwright = AsyncMock(return_value="<html>cf bypassed via pw</html>")

    html2 = await scraper.fetch_text("https://cf.example.com/deals")
    assert html2 == "<html>cf bypassed via pw</html>"
    scraper._fetch_with_playwright.assert_awaited_once()


def test_generic_html_selector_priority_prefers_sale_over_earlier_dom_price() -> None:
    """Comma-separated selectors must respect left-to-right priority, not DOM order."""
    html = """
    <div class="product" data-urun-id="35839">
        <a class="title" href="/lenovo-loq_u35839">Lenovo LOQ 15AHP9</a>
        <span class="product-price">
            <strong>90.439,20 TL</strong>
            <span class="product-price-warning">Sepette 59.999,00 TL</span>
        </span>
    </div>
    """
    site = SiteConfig(
        name="itopya",
        type="html",
        base_url="https://www.itopya.com",
        selectors=SelectorsConfig(
            item=".product[data-urun-id]",
            title="a.title, .product-body a",
            price=".product-price-warning, .product-price strong",
            old_price=".product-old-price, .old-price, .product-price strong",
            url="a.title, .product-body a",
            id_attr="data-urun-id",
        ),
    )
    cat = CategoryConfig(name="Notebook", url="https://www.itopya.com/notebook_k14")
    scraper = GenericHtmlScraper(site_config=site)
    products = scraper.parse_html(html, cat)
    assert len(products) == 1
    assert products[0].price == Decimal("59999.00")
    assert products[0].old_price == Decimal("90439.20")
