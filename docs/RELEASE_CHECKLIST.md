# JobFlow AI — Sürüm Öncesi Temizlik ve Sadeleştirme Kontrol Listesi

Geliştirme sürecinde eklenen ancak son kullanıcıya hitap etmeyen debug/geliştirici araçları, teknik jargon ve geçici kalıntılar. Boşta token harcamaması için `.agents/rules/` dışında tutulur; her sürüm aşamasına gelindiğinde ilgili maddeler temizlenir.

---

## Aşama 1 — Şimdi Yapılabilir (Aktif Geliştirmeyi Engellemez)

UX'i hemen iyileştiren ve geliştirme sürecini yavaşlatmayan sadeleştirmeler:

- [ ] **CV onay penceresindeki ham JSON editörünü kaldır/gizle:** `#cvRawJson` ve `#cvStatusBox` alanlarını kaldır ([src/web/static/index.html](../src/web/static/index.html)); yalnızca okunabilir form alanları kalsın.
- [ ] **`DRY RUN` jargonunu son kullanıcı diline çevir:** `DRY RUN` rozet ve ayar etiketlerini *"Deneme Modu"* / *"Test Mode"* olarak sadeleştir ([src/i18n/locales/tr.json](../src/i18n/locales/tr.json), [src/i18n/locales/en.json](../src/i18n/locales/en.json)).
- [ ] **`Full-Auto` seçeneğini geçici olarak pasif/gizli yap:** Tam otonom başvuru motoru tamamen hazır olana kadar `#sysAppMode` içindeki `full_auto` seçeneğini *"Yakında"* olarak pasif tut veya gizle ([src/web/static/index.html](../src/web/static/index.html)).
- [ ] **AI Şirket Kriteri testini doğru yere taşı:** Ayrı *Testler* sekmesinde tutmak yerine *Şirket Kuralları* kartının içine sade bir *"Örnek Şirket Dene"* kutusu olarak taşı ([src/web/static/index.html](../src/web/static/index.html)).

---

## Aşama 2 — Beta / Özellik Dondurma (Çekirdek Akış Stabil Olunca)

Günlük hata ayıklama ihtiyacı azaldığında yapılacak sadeleştirmeler:

- [ ] **Canlı tarama panelindeki ham logları gizle:** `[INFO] [fetching_detail]` gibi teknik log satırlarını ve `Raporu Kopyala` butonunu varsayılan kapalı bir *"Teknik Ayrıntılar / Sorun Bildir"* `<details>` alanına al; varsayılan görünümde sadece sade ilerleme göstergesi kalsın ([src/web/static/index.html](../src/web/static/index.html)).
- [ ] **İlan kartındaki ham durum geçmişi butonunu sadeleştir:** `Geçmiş` (`History` / `StateTransition`) butonunu kaldır veya sade bir zaman damgasına (*"21 Ara'da başvuruldu"*) dönüştür ([src/web/static/index.html](../src/web/static/index.html)).
- [ ] **İleri düzey AI ayarlarını katlanabilir yap:** `Thinking Level`, `Google Grounding` ve `Fallback Model` ayarlarını varsayılan kapalı bir *"Gelişmiş AI Ayarları"* bölümüne al; yeni kullanıcı sadece API anahtarını girip çalışabilsin ([src/web/static/index.html](../src/web/static/index.html)).
- [ ] **Eski tekli LLM ayar uç noktasını kaldır:** `/api/settings/llm` uç noktasını kaldırıp tüm istemcileri `/api/settings/ai` üzerinde tekilleştir ([src/web/app.py](../src/web/app.py)).

---

## Aşama 3 — v1.0 Final Yayın Öncesi (Son Temizlik Kapısı)

İlk genel sürümden hemen önce uygulanacak kesin temizlik maddeleri:

- [ ] **Tercihler > "Testler" alt sekmesini (`#pref-tests`) kaldır:** Debug amaçlı `POST /api/jobs/apply-url` aracını ve teknik `Database / LLM API` sağlık kartlarını kaldır; bağlantı durumunu sade bir göstergeye indirge ([src/web/static/index.html](../src/web/static/index.html), [src/web/app.py](../src/web/app.py)).
- [ ] **`DRY_RUN` varsayılanını gözden geçir:** Final sürümde ilk kurulumda kullanıcıya açık bir *"Deneme Modu / Gerçek Başvuru"* seçimi sun veya varsayılanı netleştir ([.env.example](../.env.example), [src/config.py](../src/config.py)).
- [ ] **Dokümanlardaki kişisel/yerel referansları temizle:** `docs/LINUX_DEPLOY.md`, `docs/ROADMAP.md` ve diğer dosyalardaki yerel IP veya makine adlarını (`192.168.1.87`, `jobflow-linux`) genel örneklere (`<SERVER_IP>`, `<HOST>`) çevir.
- [ ] **Final yayın doğrulaması:**
  - Tam `pytest` paketi yeşil
  - EN/TR i18n paritesi (`tests/test_i18n.py`)
  - Playwright görsel denetimi: Desktop (`1280×800`) + Mobil (`390×844`), Koyu/Açık tema, `scrollWidth <= innerWidth`
  - Sıfırdan temiz kurulum duman testi (Docker & Yerel)
