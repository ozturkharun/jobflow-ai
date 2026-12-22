# JobFlow AI — Kritik UX ve Sistem Akış Diyagramları

JobFlow AI için yaşayan UX, durum makinesi ve sistem akış referansı. Yeni ekran, akış veya durum değişikliği yaparken bu diyagramları esas alın ve akış değişirse ilgili diyagramı güncelleyin.

---

## 1. Kullanıcı Akışı (User Flow)

İlk kurulumdan günlük iş arama, değerlendirme ve başvuru deneyimine kadar kullanıcının uçtan uca akışı:

```mermaid
flowchart TD
    Start(["JobFlow AI Açılışı"]) --> CheckSetup{"İlk kurulum tamam mı?"}

    subgraph Setup["İlk Kurulum (Tek Seferlik)"]
        S1["noVNC üzerinden LinkedIn oturumu aç"]
        S2["Kayıtlı LinkedIn CV listesini ilk kez çek"]
        S3["Tercihler > API Bağlantıları: API anahtarı ekle"]
        S4["AI Özellikleri (1-6) için model ve düşünme seviyesi seç"]
        S5["CV ve Uyarlama > + Yeni CV Yükle (PDF / DOCX)"]
        S6["AI ayrıştırmasını incele ve profili onayla"]
        S1 --> S2 --> S3 --> S4 --> S5 --> S6
    end

    CheckSetup -- "Hayır" --> S1
    S6 --> ScanStart
    CheckSetup -- "Evet" --> ScanStart

    subgraph Daily["Günlük Kullanım (İlanlar ve Başvurular)"]
        ScanStart["Filtreleri ayarla ve Taramayı Başlat"]
        LiveProgress["Canlı Tarama İlerlemesi: Found / Processed / Hata günlüğü"]
        ListView["Anlık güncellenen İlan Listesi (Varsayılan: İş Uyumu yüksekten düşüğe)"]
        ScanStart --> LiveProgress --> ListView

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
        ApplyType{"Başvuru tipi"}

        ActionChoice -- "Skoru güncelle" --> ReEval --> Review
        ActionChoice -- "İlgilenmiyorum" --> Skip
        ActionChoice -- "Başvur" --> ApplyType

        subgraph EasyApplyFlow["Kolay Başvur (Easy Apply)"]
            EA_Modal["Kolay Başvur Penceresi aç"]
            EA_CV{"CV kaynağı seçimi"}
            EA_LI["LinkedIn'de kayıtlı CV (Varsayılan: son kullanılan CV; Yenile butonu ile güncelle)"]
            EA_App["Uygulamadaki kayıtlı CV'lerden seç"]
            EA_Tailor["Bu ilan için yeni CV uyarla (AI)"]
            EA_Submit["Başvuru akışını başlat"]
            EA_Input["Eksik form alanı varsa kullanıcıdan girdi iste (NEEDS_HUMAN_INPUT)"]
            EA_Done["APPLIED (applied_by_app)"]

            EA_Modal --> EA_CV
            EA_CV --> EA_LI --> EA_Submit
            EA_CV --> EA_App --> EA_Submit
            EA_CV --> EA_Tailor --> EA_Submit
            EA_Submit --> EA_Input --> EA_Submit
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
    OPEN --> APPLYING : Kolay Başvur başlatıldı
    OPEN --> APPLIED : Kullanıcı 'Başvurdum' işaretledi
    OPEN --> SKIPPED_BY_USER : Kullanıcı atladı
    OPEN --> FAILED : İşlem hatası

    NEEDS_HUMAN_INPUT --> OPEN : İptal veya bilgi tamamlandı
    NEEDS_HUMAN_INPUT --> APPLYING : Girdiyle başvuruya devam
    NEEDS_HUMAN_INPUT --> APPLIED : Kullanıcı dışarıda başvurdu
    NEEDS_HUMAN_INPUT --> SKIPPED_BY_USER : Kullanıcı atladı
    NEEDS_HUMAN_INPUT --> FAILED : İşlem hatası

    APPLYING --> APPLIED : Başvuru başarıyla gönderildi
    APPLYING --> NEEDS_HUMAN_INPUT : Ek soru / onay gerekiyor
    APPLYING --> OPEN : İptal edildi / vazgeçildi
    APPLYING --> FAILED : Gönderim veya tarayıcı hatası

    APPLIED --> OPEN : Yalnızca 'applied_by_user' için 'Başvuruyu Geri Al'
    SKIPPED_BY_USER --> OPEN : Geri al / tekrar aç

    FAILED --> OPEN : Yeniden sıraya al
    FAILED --> APPLYING : Başvuruyu tekrar dene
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
        CL2["blacklist (Kara Liste — uyarı gösterilir, kullanıcı yine de başvurabilir)"]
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

Kullanıcının gördüğü ön yüz (Frontstage) ile arka plandaki Playwright, 3'lü paralel AI ve şirket zenginleştirme hatlarının (Backstage) eşzamanlı çalışması ve hata/takılma geri bildirim döngüleri:

```mermaid
flowchart TD
    subgraph Frontstage["Ön Yüz (Frontstage — Web Panel ve noVNC)"]
        F1["İlan Tarama Formu ve Canlı İlerleme Paneli"]
        F2["İlan Listesi (Skorlar gelene kadar yükleniyor göstergesi)"]
        F3["İlan Kartı (AI Analizi / İlan İçeriği + Çeviri / Şirket Bilgisi)"]
        F4["Başvuru Penceresi (Tekli şimdi; Toplu / Otomatik gelecekte aynı kuyruğu kullanır)"]
        F5["noVNC Tarayıcı Görünümü (Oturum açma / doğrulama / görsel kontrol)"]
    end

    subgraph API["Uygulama / API Katmanı (FastAPI)"]
        A1["POST /api/scan (Arka plan tarama görevi)"]
        A2["GET /api/jobs ve GET /api/scan/status (Anlık yoklama)"]
        A3["POST /api/jobs/{id}/translate ve /reevaluate"]
        A4["POST /api/jobs/{id}/apply ve /mark-applied ve /unmark-applied"]
        A5["GET / POST /api/linkedin/resumes (CV listesi ve senkron)"]
    end

    subgraph Backstage["Arka Plan (Backstage — Paralel Hatlar)"]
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

        subgraph P4["Başvuru Yürütücü (Gelecek: Toplu / Otomatik Başvuru Kuyruğu)"]
            Q1["Tekli veya sıralı başvuru kuyruğu (hız limiti + durum takibi)"]
            Q2["Dry-run / canlı gönderim anahtarı"]
        end
    end

    subgraph Storage["Kalıcı Katman (Veritabanı ve Ayarlar)"]
        DB1["jobs (status, application_source, metadata_json, translations)"]
        DB2["companies (list_status, enrichment_status, company_profile_json)"]
        DB3["cv_versions ve settings (API anahtarları, modeller, tercihler)"]
    end

    subgraph Errors["Hata ve Takılma Geri Bildirim Döngüsü"]
        ER1["Modal / sayfa takılması veya timeout tespiti"]
        ER2["Canlı tarama günlüğüne WARN / ERROR + 'Raporu Kopyala'"]
        ER3["Oturum düşmesi veya Captcha -> noVNC üzerinden kullanıcı müdahalesi"]
        ER4["Eksik form alanı -> NEEDS_HUMAN_INPUT durumu ve bildirim"]
    end

    F1 --> A1 --> B1 --> B2 --> DB1
    B2 --> B3 --> DB3
    B2 -. "Beklemeden tetikle" .-> AI2
    B2 -. "Beklemeden tetikle" .-> AI3
    AI2 --> DB2
    AI3 --> DB1
    B1 -. "Tarama bitince" .-> E1 --> E2 --> DB2

    F2 --> A2 --> DB1
    A2 --> DB2
    F3 --> A3 --> AI4 --> DB1
    A3 --> AI2
    A3 --> AI3

    F4 --> A4 --> Q1 --> Q2 --> AI6 --> DB1
    F4 --> A5 --> B3
    AI5 --> DB3
    AI1 --> DB3

    B1 -. "Takılma / hata" .-> ER1 --> ER2 --> F1
    Q1 -. "Oturum / doğrulama" .-> ER3 --> F5
    AI6 -. "Eksik alan" .-> ER4 --> F4
```
