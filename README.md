# Türkiye E-Ticaret Fırsat ve Fiyat Takip Botu

Türkiye'deki teknoloji e-ticaret sitelerinde (Vatan Bilgisayar, İtopya, Gaming.gen.tr vb.) fiyat düşüşlerini, 30 günlük tarihi dip fiyatları, tekrar stoğa giren ürünleri ve "Web'e Özel" kampanyaları takip edip Telegram üzerinden bildiren asenkron Python botu.

## Özellikler

- **Akıllı Fırsat Analizi**: 30 günlük fiyat geçmişi, sahte indirim (önce zam yapıp sonra indirme) filtresi, tarihi dip tespiti, stok dönüşü ve 6 saatlik cooldown koruması.
- **Soğuk Başlangıç (Auto-Seed)**: Bir site ilk kez tarandığında veritabanına sessizce kaydedilir; Telegram'a toplu spam gitmez.
- **Esnek Scraper Mimarisi**: `curl_cffi` (TLS impersonation) + gerektiğinde otomatik async Playwright fallback; hem HTML (`GenericHtmlScraper`) hem JSON API (`ApiScraper`) desteği.
- **Güvenilir Telegram Bildirimleri**: Zengin HTML formatı, `🛒 Ürüne Git` inline butonu, rate-limit koruması, HTTP 429 `retry_after` yeniden denemesi ve `sendPhoto` -> `sendMessage` otomatik fallback.
- **Zamanlayıcı**: `APScheduler` ile her site için bağımsız periyot ve jitter desteği.

## Kurulum

```powershell
# 1. Sanal ortam oluşturun
python -m venv .venv

# 2. Bağımlılıkları yükleyin
.venv\Scripts\pip install -r requirements.txt

# 3. (Opsiyonel) Cloudflare/JS korumalı sayfalar için Chromium kurun
.venv\Scripts\playwright install chromium
```

## `.env` Ayarları

`.env.example` dosyasını `.env` olarak kopyalayıp kendi bilgilerinizi girin:

```powershell
Copy-Item .env.example .env
```

| Değişken | Açıklama |
| --- | --- |
| `TELEGRAM_BOT_TOKEN` | `@BotFather` üzerinden alınan bot token'ı |
| `TELEGRAM_CHAT_ID` | Bildirimlerin gideceği kullanıcı/grup/kanal ID'si |
| `PROXY_URL` | *(Opsiyonel)* HTTP/SOCKS5 proxy adresi |
| `DATABASE_URL` | Veritabanı bağlantısı (varsayılan: `sqlite+aiosqlite:///./data/deal_hunter.db`) |
| `LOG_LEVEL` | Log seviyesi (`DEBUG`, `INFO`, `WARNING`, `ERROR`) |

## `config.yaml` ile Yeni Site Ekleme

### HTML Tabanlı Site (`type: html`)

`config.yaml` içindeki `sites` listesine yeni bir kayıt ekleyin:

```yaml
sites:
  - name: "OrnekMagaza"
    enabled: true
    type: "html"
    base_url: "https://www.ornekmagaza.com"
    use_playwright: false
    playwright_fallback: true
    interval_seconds: 180
    jitter_seconds: 45
    min_discount_pct: 10.0
    selectors:
      item: ".product-card"
      title: ".product-title"
      price: ".product-price"
      old_price: ".old-price"
      url: "a.product-link"
      image: "img.product-img"
      stock: ".stock-status"
      badge: ".product-badge"
    categories:
      - name: "Ekran Kartları"
        url: "https://www.ornekmagaza.com/ekran-karti"
        max_pages: 2
        page_param: "page"
```

### JSON API Tabanlı Site (`type: api`)

JSON uç noktası sunan siteler için `type: "api"` ve `api_mapping` (nokta notasyonu) kullanın:

```yaml
  - name: "OrnekApiSite"
    enabled: false
    type: "api"
    base_url: "https://api.ornek.com"
    interval_seconds: 180
    jitter_seconds: 30
    min_discount_pct: 10.0
    api_mapping:
      items_path: "data.products"
      id: "id"
      title: "name"
      price: "pricing.current"
      old_price: "pricing.original"
      url: "slug"
      url_prefix: "https://www.ornek.com/urun/"
      image: "images.0.url"
      in_stock: "stock.available"
      badges: "tags"
    categories:
      - name: "Fırsatlar"
        url: "https://api.ornek.com/v1/deals"
```

## CLI Kullanım Örnekleri

```powershell
# Yardım menüsünü görüntüle
.venv\Scripts\python main.py --help

# İlk veritabanı doldurma (bildirim göndermeden tek tur)
.venv\Scripts\python main.py --seed --once

# Telegram'a göndermeden tam analiz testi (log çıktısı verir)
.venv\Scripts\python main.py --dry-run --once

# Sadece belirli bir siteyi tek seferlik tara
.venv\Scripts\python main.py --once --dry-run --site Vatan

# Sürekli zamanlayıcı modunda çalıştır (Ctrl+C ile güvenli kapanış)
.venv\Scripts\python main.py
```

Loglar hem konsola hem de `logs/deal_hunter.log` dosyasına (10 MB rotasyon, 14 gün saklama) yazılır.

## Testleri Çalıştırma

```powershell
.venv\Scripts\pytest -v
```
