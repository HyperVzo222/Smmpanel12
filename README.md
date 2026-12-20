# NovaSMM — mobil uyumlu başlangıç projesi

Bu proje Flask + SQLite tabanlı bir SMM paneli başlangıç sürümüdür. **Sağlayıcı seçilmediği için demo modunda açılır.** Demo modunda sipariş kaydı ve bakiye hareketleri uygulama içinde test edilir; harici sağlayıcıya gerçek sipariş gönderilmez.

## Kurulum (bilgisayar / Android Pydroid 3 / Termux)
1. Python 3.10+ kur.
2. Proje klasöründe `pip install -r requirements.txt` çalıştır.
3. `.env.example` dosyasını `.env` olarak kopyala.
4. `.env` içindeki `SECRET_KEY` değerini uzun ve rastgele bir değerle değiştir. `ADMIN_PASSWORD` değerini de güçlü, benzersiz bir şifre yap.
5. `python app.py` çalıştır.
6. Aynı cihazda `http://127.0.0.1:5000` adresini aç.

İlk açılışta admin kullanıcısı `.env` değerlerinden oluşturulur. `.env` dosyasını kimseyle paylaşma; kaynak kod deposuna yükleme.

## Gerçek sağlayıcı bağlantısı
`.env` dosyasında:
- `PROVIDER_API_URL`: sağlayıcının HTTPS API endpoint'i
- `PROVIDER_API_KEY`: API anahtarı

Bu adapter, yaygın SMM API biçimini kullanır:
- `POST action=services`
- `POST action=add, service, link, quantity`
- `POST action=status, order`

Sağlayıcının parametre/yanıt şeması farklıysa `Provider` sınıfını sağlayıcının resmi dokümanına göre uyarlamak gerekir. Servis içe aktarma için sağlayıcı servis yanıtında `service`, `name`, `category`, `rate`, `min`, `max` alanları beklenir. Sipariş yanıtında `order`, durum yanıtında `status` beklenir. API anahtarı asla tarayıcıya gönderilmez.

## Canlıya almadan önce
- HTTPS arkasında çalıştır; `COOKIE_SECURE=1` ayarla.
- `SECRET_KEY` ve admin şifresini değiştir.
- SQLite yerine PostgreSQL ve yedekleme kullan.
- Ödeme sağlayıcısı entegrasyonunu imzalı webhook + sunucu tarafı doğrulamayla ekle. Bu sürüm kart bilgisi toplamaz.
- Admin hesaplarında MFA, audit log ve ayrıcalık kontrolleri ekle.
- Sağlayıcının kullanım şartları, platform kuralları ve yerel mevzuata uygun servisleri kullan. Sahte etkileşim veya platform manipülasyonu hizmetlerini sunma.
- Uygulamayı `debug=False` ile bir WSGI sunucusu (ör. gunicorn) arkasında çalıştır.

## Güvenlik notları
CSRF koruması, HTTP-only/SameSite oturum çerezi, parola hashleme, istek hız sınırı, SQL parametreleri ve sunucu tarafı rol kontrolleri dahildir. Bu bir MVP/başlangıç kodudur; bağımsız güvenlik denetimi yapılmadan hassas veya yüksek hacimli canlı kullanıma açılmamalıdır.
