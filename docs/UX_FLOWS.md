# JobFlow AI — Kritik UX ve Sistem Akış Diyagramları

JobFlow AI için yaşayan UX, durum makinesi ve sistem akış referansı. Yeni ekran, akış veya durum değişikliği yaparken bu diyagramları esas alın ve akış değişirse ilgili diyagramı güncelleyin.

---

## 1. Kullanıcı Akışı (User Flow)

İlk kurulumdan (4 adımlı Hızlı Kurulum banner'ı) günlük iş arama, değerlendirme ve başvuru deneyimine kadar kullanıcının uçtan uca akışı:

```mermaid
flowchart TD
    Start(["JobFlow AI Açılışı"]) --> CheckSetup{"İlk kurulum tamam mı?"}

    subgraph Setup["İlk Kurulum (4 Adımlı Hızlı Kurulum Banner)"]
        S1["1. LinkedIn Oturumu / CAPTCHA (Docker: noVNC :6080 · Yerel: Tarayıcı Penceresi — ilk sağlıklı kontrolde CV listesi otomatik çekilir)"]
        S2["2. API Anahtarı (Tercihler > AI: API anahtarı ve model seç)"]
        S3["3. CV ve Onayla (PDF / DOCX yükle, AI ayrıştırmasını onayla)"]
        S4["4. İlk Tarama (Anahtar kelime gir ve taramayı başlat)"]
        S1 --> S2 --> S3 --> S4
    end

    CheckSetup -- "Hayır" --> S1
    S4 --> LiveProgress
    CheckSetup -- "Evet" --> ScanStart

    subgraph Daily["Günlük Kullanım (İlanlar ve Başvurular)"]
        ScanStart["Filtreleri ayarla ve Taramayı Başlat"]
        ScanCancel["İsteğe bağlı: Taramayı İptal Et"]
        LiveProgress["Canlı Tarama İlerlemesi (SSE): Found / Processed / Hata günlüğü"]
        ListView["Anlık güncellenen İlan Listesi (Varsayılan: İş Uyumu yüksekten düşüğe)"]
        ScanStart --> LiveProgress --> ListView
        LiveProgress -. "İptal" .-> ScanCancel

        Review["İlan Kartını İncele (Sekmeler: AI Eşleşme Analizi / İlan İçeriği / Şirket Bilgisi)"]
        ListView --> Review

        LangCheck{"İlan dili arayüz dilinden farklı mı?"}
        Translate["İlan İçeriğini Çevir (Önbellekli, on-demand)"]
        Review --> LangCheck
        LangCheck -- "Evet (isteğe bağlı)" --> Translate --> ActionChoice
        LangCheck -- "Hayır" --> ActionChoice

        ActionChoice{"Kullanıcı kararı"}
        ReEval["Yeniden Değerlendir (Şirket / İlan / Tümü)"]
        Skip["Atla (SKIPPED_BY_USER)"]
        Unskip["Geri Al (OPEN — /unskip)"]
        ApplyType{"Başvuru tipi"}

        ActionChoice -- "Skoru güncelle" --> ReEval --> Review
        ActionChoice -- "İlgilenmiyorum" --> Skip
        Skip -. "Geri alma" .-> Unskip --> Review
        ActionChoice -- "Başvur" --> ApplyType

        subgraph EasyApplyFlow["Kolay Başvur (Easy Apply)"]
            EA_Modal["Kolay Başvur Penceresi aç"]
            EA_CV{"CV kaynağı seçimi"}
            EA_LI["LinkedIn'de kayıtlı CV (Varsayılan: son kullanılan CV; Yenile butonu ile güncelle)"]
            EA_App["Uygulamadaki kayıtlı CV'lerden seç"]
            EA_Tailor["Bu ilan için yeni CV uyarla (AI)"]
            EA_Submit["Başvuru akışını başlat (/approve)"]
            EA_Input["Eksik form alanı varsa kullanıcıdan girdi iste (NEEDS_HUMAN_INPUT)"]
            EA_QA["Cevaplar Soru-Cevap Hafızasına (QA Memory) kaydedilir ve sonraki başvurularda otomatik kullanılır"]
            EA_Fail["Hata olursa FAILED + son hata mesajı ve 'Tekrar Dene'"]
            EA_Done["APPLIED (applied_by_app)"]

            EA_Modal --> EA_CV
            EA_CV --> EA_LI --> EA_Submit
            EA_CV --> EA_App --> EA_Submit
            EA_CV --> EA_Tailor --> EA_Submit
            EA_Submit --> EA_Input --> EA_QA --> EA_Submit
            EA_Submit --> EA_Fail -. "Tekrar Dene" .-> EA_Submit
            EA_Submit --> EA_Done
        end

        subgraph ExternalFlow["Harici Başvuru (External)"]
            EX_Link["İlan başlığına tıklayarak dış siteye git ve başvur"]
            EX_Toggle["İlan kartındaki 'Başvurdum' butonuna bas (APPLIED / applied_by_user)"]
            EX_Undo["Gerekirse '✓ Başvuruyu Geri Al' ile OPEN durumuna döndür"]
            EX_Link --> EX_Toggle -. "Geri alma" .-> EX_Undo
        end

        ApplyType -- "Easy Apply" --> EA_Modal
        ApplyType -- "External" --> EX_Link
    end
```

---

## 2. Durum Makinesi (State Diagram)

### 2.1 İlan Durum Makinesi (`JobStatus` — `src/workflow/state_machine.py`)

> Sunucu açılışında (`lifespan`), beklenmedik kapanış nedeniyle `APPLYING` durumunda asılı kalmış ilanlar `recover_stale_applying_jobs()` ile otomatik olarak `FAILED` durumuna çekilir ve `last_error` kaydedilir. Gelecekteki otomatik/toplu başvuru akışları için `can_auto_apply()` koruma kuralı yalnızca `OPEN`, AI skoru atanmış, `easy_apply` ve kara listede olmayan şirketleri kabul eder.

```mermaid
stateDiagram-v2
    [*] --> DISCOVERED : İlan taramada bulundu

    DISCOVERED --> OPEN : Değerlendirildi / hazır
    DISCOVERED --> NEEDS_HUMAN_INPUT : Ek bilgi gerekiyor
    DISCOVERED --> APPLYING : Başvuru başlatıldı
    DISCOVERED --> APPLIED : Daha önce başvurulmuş
    DISCOVERED --> SKIPPED_BY_USER : Kullanıcı atladı
    DISCOVERED --> FAILED : İşlem hatası

    OPEN --> NEEDS_HUMAN_INPUT : Formda eksik alan bulundu
    OPEN --> APPLYING : Kolay Başvur başlatıldı (Otomatikte can_auto_apply)
    OPEN --> APPLIED : Kullanıcı 'Başvurdum' işaretledi
    OPEN --> SKIPPED_BY_USER : Kullanıcı atladı
    OPEN --> FAILED : İşlem hatası

    NEEDS_HUMAN_INPUT --> OPEN : İptal veya QA Memory cevabı kaydedildi
    NEEDS_HUMAN_INPUT --> APPLYING : Girdiyle başvuruya devam
    NEEDS_HUMAN_INPUT --> APPLIED : Kullanıcı dışarıda başvurdu
    NEEDS_HUMAN_INPUT --> SKIPPED_BY_USER : Kullanıcı atladı
    NEEDS_HUMAN_INPUT --> FAILED : İşlem hatası

    APPLYING --> APPLIED : Başvuru başarıyla gönderildi
    APPLYING --> READY_TO_SUBMIT : Form dolduruldu (Yardımlı Başvuru)
    APPLYING --> NEEDS_HUMAN_INPUT : Ek soru / onay gerekiyor
    APPLYING --> OPEN : İptal edildi / vazgeçildi
    APPLYING --> FAILED : Gönderim / tarayıcı hatası veya açılışta kurtarma

    READY_TO_SUBMIT --> APPLIED : Kullanıcı onayladı / gönderildi
    READY_TO_SUBMIT --> OPEN : İptal veya açılışta kurtarma
    READY_TO_SUBMIT --> FAILED : Gönderim hatası

    APPLIED --> OPEN : Yalnızca 'applied_by_user' için 'Başvuruyu Geri Al'
    SKIPPED_BY_USER --> OPEN : 'Geri Al' (/api/jobs/{id}/unskip)

    FAILED --> OPEN : Yeniden sıraya al
    FAILED --> APPLYING : 'Tekrar Dene'
    FAILED --> SKIPPED_BY_USER : Kullanıcı atladı
```

### 2.2 İlişkili Durum ve Kaynak Alanları (`application_source`, Şirket Kuralları & Zenginleştirme)

```mermaid
flowchart LR
    subgraph AppSource["application_source (Tek Gerçek Kaynak)"]
        AS0["not_applied (Henüz başvurulmadı)"]
        AS1["applied_by_app (Uygulama gönderdi)"]
        AS2["applied_by_user (Kullanıcı işaretledi)"]
        AS3["already_applied_external (LinkedIn'de zaten başvurulmuş)"]
    end

    subgraph CompList["Company.list_status (Şirket Kuralı)"]
        CL0["neutral (Nötr — AI değerlendirmesine tabi)"]
        CL1["whitelist (Beyaz Liste — öncelikli)"]
        CL2["blacklist (Kara Liste — uyarı gösterilir, otomatik başvuru engellenir)"]
        CL0 --> CL1
        CL0 --> CL2
        CL1 --> CL0
        CL2 --> CL0
    end

    subgraph CompEnrich["Company.enrichment_status (LinkedIn Şirket Bilgisi)"]
        CE0["idle (Beklemede)"]
        CE1["pending (Kuyrukta)"]
        CE2["enriching (Yükleniyor)"]
        CE3["completed (Tamamlandı)"]
        CE4["failed (Hata — tekrar denenebilir)"]
        CE0 --> CE1 --> CE2 --> CE3
        CE2 --> CE4 --> CE1
    end
```

---

## 3. Hizmet Planı (Service Blueprint)

Kullanıcının gördüğü ön yüz (Frontstage) ile arka plandaki `BrowserCoordinator` (global Chrome kilidi ve FIFO kuyruk), `EventBus` (SSE), Playwright, 3'lü paralel AI ve şirket zenginleştirme hatlarının (Backstage) eşzamanlı çalışması:

```mermaid
flowchart TD
    subgraph Frontstage["Ön Yüz (Frontstage — Web Panel ve Tarayıcı Görünümü)"]
        F1["İlan Tarama Formu, İptal ve Canlı İlerleme Paneli"]
        F2["İlan Listesi ve Üst Bar Tarayıcı Durum Rozeti (Meşgul / Sırada)"]
        F3["İlan Kartı (AI Analizi / İlan İçeriği + Çeviri / Şirket Bilgisi / Hata & Geri Al)"]
        F4["Başvuru Penceresi (Tekli şimdi; Toplu / Otomatik aynı kuyruğu kullanır)"]
        F5["LinkedIn Oturumu / CAPTCHA (Docker: noVNC :6080 · Yerel: Tarayıcı Penceresi)"]
    end

    subgraph API["Uygulama / API Katmanı (FastAPI)"]
        A1["POST /api/scan/trigger ve POST /api/scan/cancel"]
        A2["GET /api/jobs, GET /api/scan/live ve GET /api/browser/status"]
        A3["POST /api/jobs/{id}/translate ve /reevaluate"]
        A4["POST /api/jobs/{id}/approve, /answer, /skip, /unskip, /mark-applied, /unmark-applied"]
        A5["GET / POST /api/linkedin/resumes(/sync) ve /api/companies/enrich"]
        A6["GET /api/events (Server-Sent Events — tek canlı kanal)"]
    end

    subgraph Backstage["Arka Plan (Backstage — Koordineli Paralel Hatlar)"]
        subgraph Coord["BrowserCoordinator (Global asyncio.Lock + FIFO Kuyruk)"]
            C1["Tek Chrome oturumunu korur: scan, apply, company_enrich, resume_sync, health_check"]
        end

        subgraph P1["Hat 1: Playwright Tarama Motoru"]
            B1["LinkedIn araması ve ilan listesi toplama"]
            B2["İlan detaylarını çek ve metni normalize et"]
            B3["Pasif LinkedIn CV listesi senkronu"]
        end

        subgraph P2["Hat 2: 3'lü Paralel AI Hattı (Tarama beklemez)"]
            AI1["1. cv_parser (CV ayrıştırma)"]
            AI2["2. company_qualifier (Şirket Uyumu skoru)"]
            AI3["3. job_matcher (İş Uyumu skoru)"]
            AI4["4. translator (İsteğe bağlı önbellekli çeviri)"]
            AI5["5. cv_tailor (İlana özel CV uyarlama)"]
            AI6["6. form_filler (Kolay Başvur form doldurma)"]
        end

        subgraph P3["Hat 3: Şirket Zenginleştirme (Tarama sonrası)"]
            E1["LinkedIn şirket sayfasından çalışan sayısı, sektör, konum, açıklama çek"]
            E2["Mevcut company_profile_json alanlarını koruyarak birleştir"]
        end

        subgraph Bus["EventBus (In-Process Pub/Sub)"]
            EB1["browser_status / scan_progress / job_updated / company_updated"]
        end
    end

    subgraph Storage["Kalıcı Katman (Veritabanı ve Ayarlar)"]
        DB1["jobs (status, application_source, metadata_json, last_error, translations)"]
        DB2["companies (list_status, enrichment_status, company_profile_json)"]
        DB3["cv_versions, qa_memory ve settings (API anahtarları, modeller, tercihler)"]
    end

    subgraph Errors["Hata ve Takılma Geri Bildirim Döngüsü"]
        ER1["Modal / sayfa takılması veya timeout tespiti"]
        ER2["Canlı tarama günlüğüne WARN / ERROR + 'Raporu Kopyala'"]
        ER3["Oturum düşmesi veya CAPTCHA -> LinkedIn Oturumu / CAPTCHA (Docker: noVNC :6080 · Yerel: Tarayıcı Penceresi)"]
        ER4["Eksik form alanı -> NEEDS_HUMAN_INPUT ve QA Memory kaydı"]
        ER5["Sunucu açılışında APPLYING kalan ilanlar -> otomatik FAILED kurtarması"]
    end

    F1 --> A1 --> C1 --> B1 --> B2 --> DB1
    B2 --> B3 --> DB3
    B2 -. "Beklemeden tetikle" .-> AI2
    B2 -. "Beklemeden tetikle" .-> AI3
    AI2 --> DB2
    AI3 --> DB1
    B1 -. "Tarama bitince" .-> C1
    C1 --> E1 --> E2 --> DB2

    F2 --> A2 --> DB1
    A2 --> DB2
    F3 --> A3 --> AI4 --> DB1
    A3 --> AI2
    A3 --> AI3

    F4 --> A4 --> AI6 --> DB1
    A4 --> DB3
    F4 --> A5 --> C1
    AI5 --> DB3
    AI1 --> DB3

    C1 -. "Durum yayını" .-> EB1
    A4 -. "Değişiklik yayını" .-> EB1
    EB1 --> A6 --> F2
    A6 --> F1

    B1 -. "Takılma / hata" .-> ER1 --> ER2 --> F1
    C1 -. "Oturum / doğrulama" .-> ER3 --> F5
    AI6 -. "Eksik alan" .-> ER4 --> F4
    ER5 --> DB1
```
