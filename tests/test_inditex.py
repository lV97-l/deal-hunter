from __future__ import annotations

from core.models import CategoryConfig, SiteConfig
from scrapers.inditex_scraper import InditexScraper


def test_zara_payload_parsing() -> None:
    site = SiteConfig(
        name="zara",
        type="inditex",
        base_url="https://www.zara.com",
        telegram_chat_id_env="TELEGRAM_FASHION_CHAT_ID",
        min_discount_percent=25.0,
    )
    cat = CategoryConfig(name="Elbise", url="https://www.zara.com/tr/tr/category/1/products?ajax=true")
    scraper = InditexScraper(site_config=site)

    payload = {
        "productGroups": [
            {
                "elements": [
                    {
                        "commercialComponents": [
                            {
                                "id": 601840385,
                                "name": "MİDİ ELBİSE",
                                "price": 199000,
                                "oldPrice": 299000,
                                "availability": "in_stock",
                                "seo": {"keyword": "midi-elbise", "seoProductId": "09363845"},
                                "detail": {
                                    "colors": [
                                        {
                                            "xmedia": [
                                                {"url": "https://static.zara.net/img.jpg?w={width}"}
                                            ]
                                        }
                                    ]
                                },
                            }
                        ]
                    }
                ]
            }
        ]
    }

    items = scraper._parse_zara_payload(payload, cat)
    assert len(items) == 1
    p = items[0]
    assert p.external_id == "601840385"
    assert p.price == 1990.0
    assert p.old_price == 2990.0
    assert p.url == "https://www.zara.com/tr/tr/midi-elbise-p09363845.html"
    assert p.image_url == "https://static.zara.net/img.jpg?w=750"
    assert p.in_stock is True


def test_itxrest_item_parsing() -> None:
    site = SiteConfig(
        name="bershka",
        type="inditex",
        base_url="https://www.bershka.com",
        telegram_chat_id_env="TELEGRAM_FASHION_CHAT_ID",
        min_discount_percent=25.0,
    )
    cat = CategoryConfig(name="Ceket", url="https://www.bershka.com/itxrest/3/catalog/store/1/2/category/3/product")
    scraper = InditexScraper(site_config=site)

    raw_item = {
        "id": 999111,
        "name": "Suni Deri Ceket",
        "productUrl": "suni-deri-ceket-l03200273",
        "bundleProductSummaries": [
            {
                "detail": {
                    "colors": [
                        {
                            "sizes": [
                                {"price": "249000", "oldPrice": "349000", "visibilityValue": "SHOW"},
                            ]
                        }
                    ],
                    "xmedia": [
                        {
                            "xmediaItems": [
                                {"medias": [{"url": "https://static.bershka.net/img.jpg"}]}
                            ]
                        }
                    ],
                }
            }
        ],
    }

    p = scraper._parse_itxrest_item(raw_item, cat)
    assert p is not None
    assert p.external_id == "999111"
    assert p.price == 2490.0
    assert p.old_price == 3490.0
    assert p.url == "https://www.bershka.com/tr/suni-deri-ceket-l03200273.html"
    assert p.image_url == "https://static.bershka.net/img.jpg"
    assert p.in_stock is True


def test_itxrest_skips_color_swatches() -> None:
    bershka = InditexScraper(
        site_config=SiteConfig(name="bershka", type="inditex", base_url="https://www.bershka.com")
    )
    detail_bsk = {
        "xmedia": [
            {
                "xmediaItems": [
                    {
                        "medias": [
                            {
                                "url": "https://static.bershka.net/assets/public/x/04740589047-r/04740589047-r.jpg?ts=1",
                                "extraInfo": {"originalName": "r1"},
                            },
                            {
                                "url": "https://static.bershka.net/assets/public/x/04740589047-b/04740589047-b.jpg?ts=1",
                                "extraInfo": {"originalName": "b1"},
                            },
                        ]
                    }
                ]
            }
        ]
    }
    assert bershka._extract_itxrest_image(detail_bsk).endswith("04740589047-b.jpg?ts=1")

    pb = InditexScraper(
        site_config=SiteConfig(name="pullandbear", type="inditex", base_url="https://www.pullandbear.com")
    )
    detail_pb = {
        "xmedia": [
            {
                "xmediaItems": [
                    {
                        "medias": [
                            {
                                "url": "https://static.pullandbear.net/assets/public/x/COLOR_401/COLOR_401.jpg?ts=1",
                                "extraInfo": {"originalName": "color_401"},
                            },
                            {
                                "url": "https://static.pullandbear.net/assets/public/x/07755355807-C/07755355807-C.jpg?ts=1",
                                "extraInfo": {"originalName": "c1"},
                            },
                        ]
                    }
                ]
            }
        ]
    }
    assert pb._extract_itxrest_image(detail_pb).endswith("07755355807-C.jpg?ts=1")

    detail_banner = {
        "xmedia": [
            {
                "xmediaItems": [
                    {
                        "medias": [
                            {"url": "https://static.bershka.net/assets/public/x/01021152250-e/01021152250-e.jpg?ts=1"},
                            {"url": "https://static.bershka.net/assets/public/x/01021152250-a3o/01021152250-a3o.jpg?ts=1"},
                        ]
                    }
                ]
            }
        ]
    }
    assert bershka._extract_itxrest_image(detail_banner).endswith("01021152250-a3o.jpg?ts=1")

    detail_banner_only = {
        "xmedia": [
            {
                "xmediaItems": [
                    {
                        "medias": [
                            {"url": "https://static.bershka.net/assets/public/x/01021152250-e/01021152250-e.jpg?ts=1"},
                        ]
                    }
                ]
            }
        ]
    }
    assert bershka._extract_itxrest_image(detail_banner_only).endswith("01021152250-e.jpg?ts=1")
