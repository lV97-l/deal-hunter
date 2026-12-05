# GitHub Actions ile 7/24 Ücretsiz Çalıştırma Rehberi

Bu rehberle bilgisayarın kapalıyken bile **Deal Hunter** her **10 dakikada bir** otomatik çalışır, fiyat geçmişini ayrı `db-state` branch'inde saklar ve gerçek indirim yakaladığında Telegram'dan mesaj atar.

- **Maliyet:** %100 Ücretsiz (Public repo için GitHub Actions sınırsızdır, kredi kartı gerekmez).
- **Güvenlik:** Telegram bot token'ın ve Chat ID'n koda yazılmaz; yalnızca **GitHub Secrets** içinde şifreli tutulur. `.env` dosyası `.gitignore` ile engellidir ve GitHub'a gönderilmez.

---

## Adım 1: GitHub'da Public Repo Oluştur

1. [github.com/new](https://github.com/new) adresine git.
2. **Repository name:** örn. `deal-hunter`
3. **Public** seçeneğini seç (ücretsiz sınırsız GitHub Actions için).
4. **README / .gitignore ekleme** (boş repo olsun) ve **Create repository**'ye tıkla.

---

## Adım 2: Projeyi GitHub'a Yükle

### Yöntem A — Git ile (önerilen)
Eğer bilgisayarında Git kurulu değilse önce PowerShell'de `winget install Git.Git` yazıp yeni bir PowerShell penceresi aç, ardından:

```powershell
cd "C:\Users\Laptop\.gemini\projects\fiyatsistemi"
git init -b main
git add .
git commit -m "feat: initial Real-Time Deal Hunter with GitHub Actions"
git remote add origin https://github.com/KULLANICI_ADIN/deal-hunter.git
git push -u origin main
```

> `.env`, `.venv/`, `data/` ve `logs/` klasörleri `.gitignore` ile otomatik hariç tutulur; şifrelerin GitHub'a gitmez.

### Yöntem B — Git kurmadan GitHub Desktop ile
1. [GitHub Desktop](https://desktop.github.com/) kur ve giriş yap.
2. **File → Add local repository** ile `C:\Users\Laptop\.gemini\projects\fiyatsistemi` klasörünü seç ("create a repository" uyarısı çıkarsa onayla).
3. **Commit to main** → **Publish repository** (Public seçili, "Keep this code private" işaretsiz).

---

## Adım 3: Telegram Bilgilerini GitHub Secrets'a Ekle

1. GitHub'da oluşturduğun reponun sayfasında **Settings** sekmesine tıkla.
2. Sol menüden **Secrets and variables → Actions**'a gir.
3. **New repository secret** butonuna tıklayıp şu 2 gizli değişkeni ekle:
   - **Name:** `TELEGRAM_BOT_TOKEN` → **Secret:** BotFather'dan aldığın token
   - **Name:** `TELEGRAM_CHAT_ID` → **Secret:** Kendi Chat ID numaran

---

## Adım 4: İlk Çalıştırmayı Elle Test Et

1. Reponun üst menüsünden **Actions** sekmesine tıkla.
2. Sol taraftan **Real-Time Deal Hunter** workflow'unu seç.
3. Sağdaki **Run workflow** butonuna basıp **Run workflow**'a tıkla.
4. Yeşil tik (✓) görünce kurulum tamam! İlk çalışma veritabanını `db-state` branch'ine kaydeder; bundan sonraki her 10 dakikada bir otomatik çalışıp indirim yakalayınca Telegram'dan bildirim atar.

---

## Sık Sorulanlar

- **İndirim eşiğini veya kategorileri nasıl değiştiririm?**
  GitHub üzerinden veya bilgisayarından `config.yaml` dosyasını düzenleyip `main` branch'ine pushlaman yeterli.
- **Lokal bilgisayardaki arka plan görevini kapatabilir miyim?**
  Evet, GitHub Actions aktif olduktan sonra bilgisayarında çalıştırmana gerek kalmaz.
- **GitHub 60 gün repo aktivitesi olmazsa cron'u duraklatır mı?**
  GitHub, 60 gün boyunca repoya hiç commit atılmazsa scheduled workflow'ları duraklatabilir; Actions sekmesinden tek tıkla tekrar açabilirsin.
