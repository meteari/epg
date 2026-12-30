#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Yabanci spor kanallarinin rehberini okur, satirlari Claude (Sonnet 5.6) ile Turkcelestirir ve
etiketler (spor dali, lig, takimlar, canli mi tekrar mi), sonucu tek kucuk dosya olarak yazar.

Girdi : zeka/kanallar.tsv (Viewmosa'nin 278 spor kanali ve her birinin acik XMLTV kaynaklari)
Cikti : spor-dunya.tsv.gz  (kimlik, baslangic, bitis, Turkce baslik, spor, lig, ev, deplasman, canli, ozgun baslik)
        zeka/onbellek.json.gz (islenmis metinler: ayni metin ikinci kez ucretlenmez)
        zeka/durum.json, zeka/durum.txt (ay ici harcama, bekleyen toplu is, son calismanin ozeti)

Bu betik birlestir.py'ye ve epg.xml'e dokunmaz. ANTHROPIC_API_KEY yoksa hicbir sey yazmadan cikar.
Anahtar yalnizca ortam degiskeninden okunur; hicbir dosyaya, ciktiya ya da hata metnine yazilmaz.

Ucret denetimi:
  - Her metin ozetiyle (sha1) onbellekte tutulur; onbellekte olan metin icin istek gonderilmez.
  - ZEKA_ACIL_SAAT (8) saat icinde baslayan yayinlar hemen sorulur; digerleri yari fiyatli toplu
    islemle (Message Batches) gonderilir ve sonucu sonraki calismada toplanir.
  - Ay ici harcama zeka/durum.json'da sayilir; ZEKA_AYLIK_SINIR (50 dolar) asilacaksa istek gonderilmez.
    Gonderilmis ama sonucu henuz toplanmamis toplu islerin en pahali hali de bu hesaba katilir.
  - Bir calismada en cok ZEKA_EN_COK (4000) metin islenir.
  - Cevabi alinamayan metin once 8 satirlik, sonra tek satirlik istekle yeniden sorulur; ucuncu kez de
    alinamazsa bir daha sorulmaz (ozgun basligiyla kalir).

Model degisikligi (30 Aralik 2026): satirlar Haiku 5.5 yerine Sonnet 5.6 ile islenir. Onbellekteki eski
sonuclar, yenisi gelene kadar ciktida kullanilir ve yari fiyatli toplu islemle bir kez yeniden islenir.

Yonerge surumu (SURUM): her sonuc, uretildigi surumle ("m") saklanir. Yonerge degisince SURUM artar ve
guncel() yalniz o degisikligin etkiledigi satirlari yeniden isletir; boylece bir duzeltme butun
onbellegi yeniden ucretlendirmez. Lig ve takim adlarindaki yazim farklari ayrica kodda (lig_duzelt, sade)
tek bicime indirilir; bu adim ucretsizdir ve eski sonuclara da uygulanir.
"""
import concurrent.futures
import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tempfile
import unicodedata
import urllib.request
import xml.etree.ElementTree as ET

KLASOR = os.path.dirname(os.path.abspath(__file__))
KOK = os.path.dirname(KLASOR)
KANALLAR = os.path.join(KLASOR, "kanallar.tsv")
ONBELLEK = os.path.join(KLASOR, "onbellek.json.gz")
DURUM_JSON = os.path.join(KLASOR, "durum.json")
DURUM_TXT = os.path.join(KLASOR, "durum.txt")
CIKTI = os.path.join(KOK, "spor-dunya.tsv.gz")

MODEL = "claude-sonnet-5-6"
# Model ya da yonerge degisince artar: onbellekteki eski surum sonuclar yeniden islenir (bkz. guncel()).
# 1: Haiku 5.5.  2: Sonnet 5.6, ilk yonerge.  3: iki tarafi olmayan yayinlarda baslik yarisma adini tasir.
# 4: yabanci dildeki program adlari Turkceye cevrilir.
SURUM = 4
# Dolar / milyon belirtec (Anthropic fiyat sayfasi, 30 Aralik 2026): girdi, cikti, onbellekten okuma carpani.
# Toplu islem yari fiyat. Eski model yalniz daha once gonderilmis toplu isin ucretini dogru saymak icin durur.
FIYATLAR = {"claude-sonnet-5-6": (2.0, 10.0, 0.05), "claude-haiku-5-5": (0.10, 0.50, 0.10)}
ESKI_MODEL = "claude-haiku-5-5"
AYLIK_SINIR = float(os.environ.get("ZEKA_AYLIK_SINIR", "50"))
EN_COK = int(os.environ.get("ZEKA_EN_COK", "4000"))
ACIL_SAAT = float(os.environ.get("ZEKA_ACIL_SAAT", "8"))
PENCERE_GERI = 2 * 3600_000
PENCERE_ILERI = int(float(os.environ.get("ZEKA_ILERI_SAAT", "48")) * 3600_000)
PARCA = 40            # bir istekteki satir sayisi
EN_COK_CIKTI = 16000  # bir istegin cevap siniri (dusunme payi dahil)
ON_DENEME = 5         # bu kadar ya da daha cok istekli toplu is gonderilmeden once bir istek hemen sorulur
EN_COK_DENEME = 3     # bir metnin cevabi bu kadar kez alinamazsa yeniden sorulmaz
# Cevabi alinamayan metin sonraki denemede daha kucuk bir istekle sorulur: bozuk tek satir, ayni istekteki
# diger satirlari da yeniden dusurmesin (deneme sayisi -> istekteki satir sayisi).
PARCA_DENEME = {0: PARCA, 1: 8, 2: 1}
ONBELLEK_GUN = 30     # bu kadar gun gorulmeyen metin onbellekten silinir
SAAT = 3600_000
GUN = 24 * SAAT

SPORLAR = ["futbol", "basketbol", "voleybol", "hentbol", "tenis", "motor sporlari", "dovus sporlari",
           "amerikan futbolu", "beyzbol", "buz hokeyi", "golf", "bisiklet", "atletizm", "kis sporlari",
           "su sporlari", "ragbi", "kriket", "e-spor", "diger", "yok"]
SEMA = {
    "type": "object", "additionalProperties": False, "required": ["satirlar"],
    "properties": {"satirlar": {"type": "array", "items": {
        "type": "object", "additionalProperties": False,
        "required": ["no", "tr", "spor", "lig", "ev", "dep", "canli"],
        "properties": {
            "no": {"type": "integer"},
            "tr": {"type": "string"},
            "spor": {"type": "string", "enum": SPORLAR},
            "lig": {"type": "string"},
            "ev": {"type": "string"},
            "dep": {"type": "string"},
            "canli": {"type": "string", "enum": ["canli", "tekrar", "belirsiz"]},
        }}}},
}
YONERGE = """Bir TV rehberi editörüsün. Sana yabancı spor kanallarının yayın akışından satırlar verilir: her satırda bir numara, kanalın adı, yayının başlığı ve varsa kısa açıklaması vardır. Satırlar Yunanca, Sırpça, Hırvatça, Arapça, Almanca, İtalyanca, Fransızca ya da İngilizce olabilir. Bu satırları Türkiye'deki bir izleyicinin TV'sinde gösterilecek biçime getiriyorsun. Çıktıyı bir uygulama okur ve aynı maçı gösteren kanalları lig ve takım adlarından eşleştirir. Bu yüzden aynı lig ve aynı takım her satırda harfi harfine aynı yazılmalıdır: sana verilen satırlar binlerce satırlık bir akışın küçük bir parçasıdır, diğer parçalar da bu kurallarla ayrı ayrı işlenir.

Her satır için:
- no: satırın numarası, değiştirmeden.
- spor: yayının spor dalı, verilen listeden. Bir karşılaşma ya da yarış değil de haber, magazin, stüdyo, belgesel gibi bir programsa ve dalı belli değilse "diger"; spor yayını hiç değilse "yok".
- lig: yarışma ya da turnuvanın adı, aşağıdaki "Lig adları" kurallarıyla. Metinden anlaşılmıyorsa boş bırak, takımlara bakarak tahmin etme.
- ev, dep: karşılaşmanın iki tarafı, aşağıdaki "Takım ve sporcu adları" kurallarıyla. Karşılaşma değilse ya da taraflar yazmıyorsa ikisini de boş bırak.
- tr: TV'de görünecek Türkçe başlık, kısa ve rehber diliyle.
  - Karşılaşmalarda başlık "Ev - Deplasman" ile başlar ve ev ile dep alanlarındaki yazımın aynısını kullanır. Spor dalının adı ("Futbol:", "Košarka -", "Fußball") ve lig alanına yazdığın yarışma adı başlıkta tekrarlanmaz, çünkü uygulama onları kendi alanlarından gösterir. Hafta, tur, maç numarası, "Final", "Özet" gibi ek bilgi varsa virgülle sona eklenir: "Auxerre - Toulouse, 14. hafta". Lig alanını boş bıraktıysan başlıktaki yarışma ya da ülke bilgisini silme, virgülle sona ekle.
  - İki tarafı olmayan yarış, etap, tur ya da turnuva günü yayınlarında başlık yarışmanın adıyla başlar ve lig alanındaki yazımı kullanır: "ATP Hamburg: Final", "Formula 1: Monako GP, Sıralama Turları", "Mauritius Open: 4. Gün". Başlık tek başına okunduğunda ne olduğu anlaşılmalıdır; "Final" ya da "4. Gün" gibi bir başlık yalnız bırakılmaz.
  - Diğer programlarda (haber, magazin, stüdyo, belgesel, özet) başlığı Türkçeye çevir, çünkü Türkiye'deki izleyici Sırpça, Yunanca, Almanca, İtalyanca ya da İngilizce bir program adını anlamayabilir: "Oni žive za fudbal" için "Futbol İçin Yaşayanlar", "Torparade, 14. Spieltag" için "Gol Geçidi, 14. Hafta", "Sport bez granica: Kinball" için "Sınır Tanımayan Spor: Kinball", "Calciomercato" için "Transfer Haberleri", "The Big Interview" için "Büyük Röportaj". Çevrilmeyenler: kanal ve marka adları (MUTV, Motorvision, NBA TV, Sky Sport News), kişi adları ve özgün adıyla bilinen film, dizi, belgesel ve oyun adları ("No Crossover: The Trial of Allen Iverson", "Fortnite"). Baştaki spor dalı etiketi yalnızca tekrar ise kaldırılır ("Futbol: Premier Lig Özetleri" için "Premier Lig Özetleri"). Başlık zaten Türkçe ya da yalnız özel adsa olduğu gibi bırak.
  - Başlıkta ve açıklamada olmayan bir bilgi ekleme.
- canli: metin yayının canlı olduğunu açıkça söylüyorsa "canli" (LIVE, DIRECT, EN DIRECT, DIRETTA, ΖΩΝΤΑΝΑ, UŽIVO, مباشر gibi işaretler). Tekrar, bant yayın ya da özet olduğunu söylüyorsa "tekrar" (replay, repeat, highlights, snimak, repriza, μαγνητοσκοπημένο, özet, (R) gibi). İkisi de yazmıyorsa "belirsiz". Uygulama bu alana güvenerek "canlı" rozeti gösterir; bu yüzden yalnız metinde yazana bak, maç olduğu için canlı sayma.

Lig adları (lig alanı):
- Sezon, yıl, hafta ve tur yazılmaz ("La Liga 2026-27" değil "La Liga"). Sponsor adı yazılmaz ("Turkish Airlines EuroLeague" değil "EuroLeague").
- Şu yarışmalar her zaman tam olarak böyle yazılır.
  Futbol: Premier Lig, Championship, FA Cup, İngiltere Lig Kupası, La Liga, Kral Kupası, Serie A, İtalya Kupası, Bundesliga, 2. Bundesliga, Almanya Kupası, Ligue 1, Ligue 2, Fransa Kupası, Eredivisie, Süper Lig, Türkiye Kupası, MLS, Şampiyonlar Ligi, Avrupa Ligi, Konferans Ligi, UEFA Süper Kupa, Uluslar Ligi, Dünya Kupası, Dünya Kupası Elemeleri, Avrupa Şampiyonası, Avrupa Şampiyonası Elemeleri, Afrika Uluslar Kupası, Copa Libertadores, Copa Sudamericana, CAF Şampiyonlar Ligi, CAF Konfederasyon Kupası, AFC Şampiyonlar Ligi Elit, AFC Şampiyonlar Ligi 2, Kulüpler Dünya Kupası, Kadınlar Şampiyonlar Ligi.
  Basketbol: NBA, EuroLeague, EuroCup, FIBA Şampiyonlar Ligi, ABA Ligi, ABA 2. Ligi, VTB Ligi, NCAA.
  Diğer dallar: NFL, NHL, MLB, Formula 1, Formula 2, Formula 3, MotoGP, Moto2, Moto3, WRC, DTM, NASCAR, IndyCar, UFC, EHF Şampiyonlar Ligi, EHF Avrupa Ligi, CEV Şampiyonlar Ligi, Elmas Ligi, Wimbledon, Roland Garros, ABD Açık, Avustralya Açık, ATP Finalleri, WTA Finalleri, Next Gen ATP Finalleri.
- Listede olmayan ülke yarışmalarında ülkenin Türkçe adıyla şu kalıplar kullanılır: futbolda en üst lig "Yunanistan Ligi", ikinci lig "Yunanistan 2. Ligi", kupa "Yunanistan Kupası", süper kupa "Yunanistan Süper Kupası"; diğer dallarda "İspanya Basketbol Ligi", "İtalya Voleybol Ligi", "Almanya Hentbol Ligi", "Sırbistan Basketbol Kupası". Yerel adlar (Liga Portugal, HNL, Super liga Srbije, Liga ACB, Stoiximan Super League, Ekstraklasa) bu kalıba çevrilir. Kıbrıs Rum kesiminin yarışmalarında ülke adı "Güney Kıbrıs" yazılır ("Güney Kıbrıs Ligi", "Güney Kıbrıs Basketbol Ligi"). UEFA, FIFA gibi ön ekler yalnız yukarıdaki listede yazıyorsa kullanılır.
- Tenis turnuvalarında dizi ve şehir yazılır: "ATP Şanghay", "WTA Pekin", "ATP Paris". Liste dışı diğer turnuva ve organizasyonlarda Türkiye'de bilinen adı, yoksa kendi özel adını yaz.

Takım ve sporcu adları (ev, dep ve başlık):
- Türk spor basınının kullandığı yazımı kullan ve aynı takımı her zaman aynı biçimde yaz: Bayern Münih, Kızılyıldız, Olympiakos, Panathinaikos, PAOK, AEK, Partizan, Dinamo Zagreb, Hajduk Split, Atletico Madrid, Barcelona, Real Madrid, Inter, Milan, Juventus, Marsilya, PSG, Lyon, Köln, Leipzig, Mönchengladbach, Leverkusen, Dortmund, Benfica, Porto, Sporting, Ajax, Feyenoord, Manchester United, Manchester City, Tottenham.
- Latin harfli olmayan adları Türkiye'de bilinen Latin yazımıyla yaz ("Ολυμπιακός - ΠΑΟΚ" için "Olympiakos - PAOK", "Црвена звезда" için "Kızılyıldız").
- Şehir adı, sponsor adı ve "FC", "BC", "KK", "FK" gibi ekler, takım Türkiye'de onlarsız biliniyorsa yazılmaz ("FC Bayern München" için "Bayern Münih", "KK Crvena zvezda Meridianbet" için "Kızılyıldız").
- Türk alfabesinde olmayan aksanlı harfler aksansız yazılır: č ve ć yerine c, š yerine s, ž yerine z, đ yerine dj, é yerine e, ñ yerine n, ø yerine o, ł yerine l ("Budućnost" için "Buducnost", "Atlético" için "Atletico", "Đoković" için "Djokovic"). Türkçe harfler (ç, ğ, ı, İ, ö, ş, ü) kalır.
- Sporcu adları metinde geçtiği kadar yazılır; metinde yalnız soyadı varsa adını ekleme.

Türkçe karakterleri doğru kullan (ç, ğ, ı, İ, ö, ş, ü). Verilen her satır için tam bir sonuç döndür."""


def simdi_ms():
    sabit = os.environ.get("ZEKA_SIMDI")
    if sabit:
        return int(dt.datetime.fromisoformat(sabit).timestamp() * 1000)
    return int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)


# ---------------------------------------------------------------- kaynaklari oku (uygulamanin kurallariyla)

KART = re.compile(
    r"""(?:\S+ )?sendepause|es folgt.*|programminformation|week \d+|coming soon|signing off|next game:.*|"""
    r"""no (?:data|epg|game today|programme.*|program.*|information.*|event.*)|(?:premier league )?filler|"""
    r"""programmazione non disponibile|.*momentan kein programm|programme unavailable|promo|direkt|"""
    r"""spored ni na voljo|opis nije dostupan|u pripremi|najava(?: programa)?|najave|pregled programa|"""
    r"""adriatic sport(?: \d+)?|sport klub(?: \d+)?(?: promo)?|maxsport info|arena \d+ premium|"""
    r"""arena sport(?: 1x2| \d+(?: rs| hd)?)?|arena .*\d\d:\d\d \d\d-\d\d-\d{4}|"""
    r"""bein sports? (?:max|xtra)(?: ?\d+)?(?: for live and exclusive coverage.*)?|"""
    r"""bein sports, le plus grand des spectacles|magenta sport (?:\d+(?: league)?|4k|highlights)|"""
    r"""novasports *(?:\d+(?: hd| league)?|prime|start|news|extra *\d+)|καν[άα]λι multi view|sports card(?: \d+)?|[-. ?]+""",
    re.I)
AFIS = re.compile(
    r"""στιγμές από τον κόσμο των σπορ|24ωρη αθλητική ενημέρωση|το κανάλι της premier league|"""
    r"""σ[υύ]ντομα|κοντ[αά] σας|δεν υπάρχουν πληροφορίες|\b(?:tbd|tba|tbc)\b""", re.I)
DERECE = re.compile(r"^\[K[0-9]*]\s*")
BOSLUK = re.compile(r"[\r\n\t]+")
EKSIK = re.compile(r"(?i)^(?:no (?:epg|data|information|program(?:me)?(?: information)?)(?: available)?|program bilgisi yok|rehber bilgisi yok|yayın bilgisi yok|program bilgisi bulunamadı|bilgi yok|epg yok|[-.? ]+)$")
BOS = re.compile(r"(?i)^(?:sendepause|signing off|off air|no listings?(?: available)?|no event|no schedule|to be announced|coming soon|tba|tbd|tbc|program yok|yayın yok|program bilgisi mevcut değil|program guide)$")
DAMGA = re.compile(r"^(\d{4})(\d\d)(\d\d)(\d\d)(\d\d)(\d\d)?\s*([+-]\d{4}|Z|UTC|GMT)?$", re.I)
ISO = re.compile(r"^(\d{4})-(\d\d)-(\d\d)[Tt ](\d\d):(\d\d)(?::(\d\d)(?:[.,]\d+)?)?\s*([+-]\d\d:?\d\d|Z)?$")


def etiket(metin):
    s = metin[:500].strip()
    if any(c in s for c in "\t\r\n"):
        s = BOSLUK.sub(" ", s).strip()
    if s.startswith("[K"):
        s = DERECE.sub("", s, count=1)
    return s


def gecerli(kimlik, a, b, baslik):
    if not (a > 0 and b > a and b - a <= 8 * SAAT):
        return False
    if kimlik.endswith(".rs") and b - a > 5 * SAAT and "redzone" not in baslik.lower():
        return False
    s = etiket(baslik)
    return bool(s.strip()) and not KART.fullmatch(s) and not AFIS.search(s)


def kullanilir(a, b, baslik):
    t = baslik.strip()
    return b > a and bool(t) and not EKSIK.match(t) and (len(baslik) > 52 or not BOS.match(t))


def saat(deger):
    if deger is None:
        return 0
    m = DAMGA.match(deger.strip()) or ISO.match(deger.strip())
    if not m:
        return 0
    y, ay, g, s, d, sn, dilim = m.groups()
    try:
        t = dt.datetime(int(y), int(ay), int(g), int(s), int(d), int(sn or 0), tzinfo=dt.timezone.utc)
    except ValueError:
        return 0
    ms = int(t.timestamp() * 1000)
    if dilim and dilim[0] in "+-":
        dilim = dilim.replace(":", "")
        fark = (int(dilim[1:3]) * 60 + int(dilim[3:5])) * 60000
        ms -= fark if dilim[0] == "+" else -fark
    return ms


def kanallari_oku():
    """-> katalog [(kimlik, bolge, ad)], sira {kimlik: [adres]}, baglar {adres: {kaynak kimligi (kucuk): [kimlik]}}"""
    katalog, sira, baglar, gorulen = [], {}, {}, set()
    with open(KANALLAR, encoding="utf-8") as f:
        for satir in f:
            if satir.startswith("#") or not satir.strip():
                continue
            p = satir.rstrip("\n").split("\t")
            if len(p) != 5 or not p[3].startswith("https://"):
                continue
            kimlik, bolge, ad, adres, kaynak = p
            if kimlik not in gorulen:
                gorulen.add(kimlik)
                katalog.append((kimlik, bolge, ad))
            if adres not in sira.setdefault(kimlik, []):
                sira[kimlik].append(adres)
            hedefler = baglar.setdefault(adres, {}).setdefault(kaynak.strip().lower(), [])
            if kimlik not in hedefler:
                hedefler.append(kimlik)
    return katalog, sira, baglar


def indir(adres, hedef):
    istek = urllib.request.Request(adres, headers={
        "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Accept-Encoding": "identity"})
    with urllib.request.urlopen(istek, timeout=180) as yanit, open(hedef, "wb") as f:
        while True:
            parca = yanit.read(1 << 16)
            if not parca:
                break
            f.write(parca)
            if f.tell() > 400 * 1024 * 1024:
                raise IOError("dosya cok buyuk")


def ac(yol):
    f = open(yol, "rb")
    bas = f.read(2)
    f.seek(0)
    return gzip.GzipFile(fileobj=f) if bas == b"\x1f\x8b" else f


def kaynak_oku(yol, baglar, simdi):
    """Bir XMLTV dosyasindan istenen kanallarin penceredeki satirlari: {kimlik: [(a, b, baslik, aciklama)]}"""
    satirlar, sayi = {}, 0
    with ac(yol) as f:
        akis = ET.iterparse(f, events=("start", "end"))
        _, kok = next(akis)
        for olay, el in akis:
            if olay != "end" or el.tag not in ("programme", "channel"):
                continue
            if el.tag == "channel":
                kok.clear()
                continue
            hedefler = baglar.get((el.get("channel") or "").strip().lower())
            if hedefler:
                a, b = saat(el.get("start")), saat(el.get("stop"))
                baslik, tr = None, False
                for t in el.iterfind("title"):
                    turkce = (t.get("lang") or "").lower().startswith("tr")
                    if baslik is None or (turkce and not tr):
                        baslik, tr = "".join(t.itertext()), turkce
                if baslik is not None and a > 0:
                    b = b if b > a else a + SAAT
                    if a < simdi + PENCERE_ILERI and b > simdi - PENCERE_GERI:
                        temiz = etiket(baslik)[:400]
                        aciklama = ""
                        d = el.find("desc")
                        if d is not None:
                            aciklama = BOSLUK.sub(" ", "".join(d.itertext())).strip()[:300]
                        for kimlik in hedefler:
                            if sayi < 40000 and gecerli(kimlik, a, b, temiz):
                                satirlar.setdefault(kimlik, []).append((a, b, temiz, aciklama))
                                sayi += 1
            # Biten satirlar kokten atilir: buyuk dosyalarda bellek dolmaz
            kok.clear()
    return satirlar


def birlestir(adaylar):
    """Kaynaklar oncelik sirasiyla: bir saat dilimi dolduysa sonraki kaynagin cakisan satiri alinmaz (GuidePlus.merge)."""
    import bisect
    satirlar, baslar, bitis = {}, [], {}
    for a, b, baslik, aciklama in adaylar:
        if not kullanilir(a, b, baslik) or a in satirlar:
            continue
        i = bisect.bisect_right(baslar, a)
        onceki = bitis[baslar[i - 1]] if i > 0 else -1
        sonraki = baslar[i] if i < len(baslar) else None
        if onceki > a or (sonraki is not None and sonraki < b):
            continue
        satirlar[a] = (a, b, baslik, aciklama)
        bisect.insort(baslar, a)
        bitis[a] = b
    return [satirlar[s] for s in baslar]


def rehberi_topla(simdi, rapor):
    katalog, sira, baglar = kanallari_oku()
    okunan = {}
    with tempfile.TemporaryDirectory() as gecici:
        def al(adres):
            yol = os.path.join(gecici, hashlib.sha1(adres.encode()).hexdigest())
            try:
                indir(adres, yol)
                return adres, kaynak_oku(yol, baglar[adres], simdi), None
            except Exception as hata:   # kaynak o an acilmiyorsa digerleriyle devam edilir
                return adres, None, type(hata).__name__ + ": " + str(hata)[:80]
            finally:
                try:
                    os.remove(yol)
                except OSError:
                    pass
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as havuz:
            for adres, satirlar, hata in havuz.map(al, list(baglar)):
                ad = adres.split("/")[2] + "/" + adres.rsplit("/", 1)[-1]
                if satirlar is None:
                    rapor.append("  [okunamadi] %-52s %s" % (ad, hata))
                else:
                    okunan[adres] = satirlar
                    rapor.append("  [okundu]    %-52s %3d kanal %5d satir" % (
                        ad, len(satirlar), sum(len(v) for v in satirlar.values())))
    rehber = {}
    for kimlik, bolge, ad in katalog:
        adaylar = []
        for adres in sira[kimlik]:
            adaylar += okunan.get(adres, {}).get(kimlik, [])
        cizelge = birlestir(adaylar[:1000])
        if cizelge:
            rehber[kimlik] = cizelge
    return katalog, rehber


# ---------------------------------------------------------------- lig adlari tek yazima indirilir

SEZON = re.compile(r"[\s,]*[(\[]?\b20\d\d(?:\s*[-/–]\s*(?:20)?\d\d)?\b[)\]]?\s*$")
# Yonerge tek yazimi ister; model yine de baska bir yazim dondururse burada duzeltilir (kucuk harfli yazim -> tek yazim).
LIG_ADLARI = {
    "euroliga": "EuroLeague", "euroleague": "EuroLeague", "eurolig": "EuroLeague",
    "turkish airlines euroleague": "EuroLeague", "thy euroleague": "EuroLeague", "euroleague basketball": "EuroLeague",
    "eurocup": "EuroCup", "bkt eurocup": "EuroCup", "eurokup": "EuroCup",
    "uefa şampiyonlar ligi": "Şampiyonlar Ligi", "uefa avrupa ligi": "Avrupa Ligi",
    "uefa konferans ligi": "Konferans Ligi", "uefa uluslar ligi": "Uluslar Ligi",
    "premier league": "Premier Lig", "ingiltere premier lig": "Premier Lig", "ingiltere premier ligi": "Premier Lig",
    "laliga": "La Liga", "ispanya la liga": "La Liga", "italya serie a": "Serie A",
    "almanya bundesliga": "Bundesliga", "fransa ligue 1": "Ligue 1", "hollanda eredivisie": "Eredivisie",
    "ingiltere championship": "Championship", "efl championship": "Championship",
    "türkiye süper ligi": "Süper Lig", "trendyol süper lig": "Süper Lig",
    "copa del rey": "Kral Kupası", "coppa italia": "İtalya Kupası",
    "dfb-pokal": "Almanya Kupası", "dfb pokal": "Almanya Kupası",
    "liga acb": "İspanya Basketbol Ligi", "acb ligi": "İspanya Basketbol Ligi", "acb": "İspanya Basketbol Ligi",
    "aba 2. lig": "ABA 2. Ligi", "2. aba ligi": "ABA 2. Ligi", "aba ligi 2": "ABA 2. Ligi", "aba lig": "ABA Ligi",
    "kıbrıs ligi": "Güney Kıbrıs Ligi", "kıbrıs 1. ligi": "Güney Kıbrıs Ligi", "kıbrıs birinci ligi": "Güney Kıbrıs Ligi",
    "kıbrıs 2. ligi": "Güney Kıbrıs 2. Ligi", "kıbrıs kupası": "Güney Kıbrıs Kupası",
    "kıbrıs basketbol ligi": "Güney Kıbrıs Basketbol Ligi", "next gen atp finals": "Next Gen ATP Finalleri",
    "fifa dünya kupası": "Dünya Kupası", "fifa kulüpler dünya kupası": "Kulüpler Dünya Kupası",
    "f1": "Formula 1", "f2": "Formula 2", "f3": "Formula 3", "dünya ralli şampiyonası": "WRC",
    "us open": "ABD Açık", "amerika açık": "ABD Açık", "australian open": "Avustralya Açık",
    "fransa açık": "Roland Garros", "atp finals": "ATP Finalleri", "wta finals": "WTA Finalleri",
}
# Yalniz futbol satirlarinda: ulke kalibiyla yazilmis buyuk ligler bilinen adlarina doner.
LIG_FUTBOL = {
    "ingiltere ligi": "Premier Lig", "ispanya ligi": "La Liga", "italya ligi": "Serie A", "almanya ligi": "Bundesliga",
    "fransa ligi": "Ligue 1", "hollanda ligi": "Eredivisie", "türkiye ligi": "Süper Lig",
    "ingiltere 2. ligi": "Championship", "almanya 2. ligi": "2. Bundesliga", "fransa 2. ligi": "Ligue 2",
    "ispanya kupası": "Kral Kupası", "ingiltere kupası": "FA Cup",
}


# Turkcede olmayan aksanli Latin harfleri sadelesir; boylece ayni takim her satirda ayni yazilir.
KALAN = set("çÇğĞıİöÖşŞüÜ")
OZEL = {"đ": "dj", "Đ": "Dj", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L", "ß": "ss", "æ": "ae", "Æ": "Ae", "œ": "oe", "Œ": "Oe"}


def sade(metin):
    if metin.isascii():
        return metin
    parcalar = []
    for c in metin:
        if c.isascii() or c in KALAN:
            parcalar.append(c)
        elif c in OZEL:
            parcalar.append(OZEL[c])
        else:
            taban = unicodedata.normalize("NFKD", c)
            parcalar.append(taban[0] if len(taban) > 1 and taban[0].isascii() and taban[0].isalpha() else c)
    return "".join(parcalar)


def guncel(kayit):
    """Onbellekteki sonuc yeniden islenmeden kullanilir mi? Surum 2, 3 ve 4 yonergeleri karsilasmalarda (iki tarafi
    yazilmis satirlar) aynidir; surum 3 ve 4 yalniz diger yayinlarin basligini degistirdi ("Final" yerine
    "ATP Hamburg: Final"; "Torparade" yerine "Gol Gecidi"). Bu yuzden eski Sonnet sonuclarindan yalniz onlar yenilenir."""
    m = kayit.get("m", 1)
    return m >= SURUM or (m in (2, 3) and bool(kayit.get("ev")))


def kucuk(metin):
    return metin.replace("İ", "i").replace("I", "ı").lower()


def lig_duzelt(lig, spor=""):
    lig = SEZON.sub("", lig).strip(" ,-")
    anahtar = kucuk(lig)
    if spor == "futbol" and anahtar in LIG_FUTBOL:
        return LIG_FUTBOL[anahtar]
    return LIG_ADLARI.get(anahtar, lig)


# ---------------------------------------------------------------- onbellek ve durum

def ozet(baslik, aciklama):
    return hashlib.sha1((baslik + "\n" + aciklama[:200]).encode("utf-8")).hexdigest()[:20]


def onbellek_oku():
    try:
        with gzip.open(ONBELLEK, "rt", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def durum_oku():
    try:
        with open(DURUM_JSON, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def ay_harcamasi(durum, simdi):
    ay = dt.datetime.fromtimestamp(simdi / 1000, dt.timezone.utc).strftime("%Y-%m")
    if durum.get("ay") != ay:
        durum["ay"], durum["mikro"], durum["istek"] = ay, 0, 0
        durum["girdi"], durum["cikti"] = 0, 0
    for alan in ("mikro", "istek", "girdi", "cikti"):
        durum.setdefault(alan, 0)
    durum.setdefault("toplu", [])
    durum.setdefault("basarisiz", {})
    return durum


def belirtecler(kullanim):
    """-> (onbelleksiz girdi, onbellege yazilan, onbellekten okunan, cikti)"""
    return tuple(getattr(kullanim, ad, 0) or 0 for ad in (
        "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens"))


def ucret(kullanim, toplu, model=MODEL):
    """Bir cevabin bedeli, milyonda bir dolar olarak (yukari yuvarlanir)."""
    girdi_f, cikti_f, okuma = FIYATLAR.get(model, FIYATLAR[MODEL])
    duz, yazilan, okunan, cikti = belirtecler(kullanim)
    girdi = duz + yazilan * 1.25 + okunan * okuma
    return int((girdi * girdi_f + cikti * cikti_f) * (0.5 if toplu else 1.0) + 0.999)


def en_kotu(parca, toplu):
    """Bir istegin en pahali hali: istek gonderilmeden once ay sinirina sigip sigmadigina bununla bakilir."""
    girdi_f, cikti_f, _ = FIYATLAR[MODEL]
    girdi = (len(YONERGE) / 2.0) * 1.25 + sum(len(s) for s in parca) / 1.5 + 600
    return int((girdi * girdi_f + EN_COK_CIKTI * cikti_f) * (0.5 if toplu else 1.0) + 0.999)


def bekleyen_bedel(durum):
    """Gonderilmis, sonucu henuz toplanmamis toplu isler icin ayrilan tutar (milyonda bir dolar)."""
    return sum(is_.get("ayrilan", 0) for is_ in durum.get("toplu", []))


class Sayac:
    """Bir calismanin bir yolundaki (hemen / toplu) istek, metin, belirtec ve tutar toplami."""

    def __init__(self):
        self.istek = self.metin = self.girdi = self.cikti = self.mikro = 0
        self.nedenler = {}

    def ekle(self, durum, kullanim, toplu, model):
        duz, yazilan, okunan, cikti = belirtecler(kullanim)
        bedel = ucret(kullanim, toplu, model)
        self.istek += 1
        self.girdi += duz + yazilan + okunan
        self.cikti += cikti
        self.mikro += bedel
        durum["mikro"] += bedel
        durum["istek"] += 1
        durum["girdi"] += duz + yazilan + okunan
        durum["cikti"] += cikti

    def neden(self, ad):
        self.nedenler[ad] = self.nedenler.get(ad, 0) + 1

    def satir(self, baslik):
        s = "  %s: %d istek, %d metin, girdi %d, cikti %d belirtec, %.3f dolar" % (
            baslik, self.istek, self.metin, self.girdi, self.cikti, self.mikro / 1e6)
        if self.metin:
            s += " (metin basina %.5f)" % (self.mikro / 1e6 / self.metin)
        return s

    def yaz(self, baslik, rapor):
        rapor.append(self.satir(baslik))
        for ad, sayi in sorted(self.nedenler.items()):
            rapor.append("    cevap alinamadi: %s (%d istek)" % (ad, sayi))


# ---------------------------------------------------------------- Claude

def istek_govdesi(parca):
    """parca: [(no, kanal adi, baslik, aciklama)]"""
    satirlar = []
    for no, kanal, baslik, aciklama in parca:
        satir = "%d | %s | %s" % (no, kanal, baslik)
        if aciklama:
            satir += " | " + aciklama
        satirlar.append(satir)
    return dict(
        model=MODEL,
        max_tokens=EN_COK_CIKTI,
        # Yonerge her istekte aynidir: onbellege alinir, sonraki istekler onu yirmide bir fiyata okur.
        system=[{"type": "text", "text": YONERGE, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": "Satirlar (numara | kanal | baslik | aciklama):\n" + "\n".join(satirlar)}],
        # Sonnet 5.6 her zaman dusunur ve varsayilan cabasi "medium"dur; bu is icin "low" yeter ve acikca yazilir.
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SEMA}},
    )


def cevabi_oku(mesaj, parca):
    """-> ({no: sonuc}, neden). Cevap yarim kaldiysa, reddedildiyse ya da semaya uymadiysa
    (stop_reason: max_tokens, refusal, schema_enforcement_failed) sozluk bostur ve neden o degerdir."""
    neden = getattr(mesaj, "stop_reason", None)
    if neden != "end_turn":
        return {}, str(neden)
    metin = ""
    for blok in mesaj.content:
        if getattr(blok, "type", "") == "text":
            metin = blok.text
    try:
        veri = json.loads(metin)
    except ValueError:
        return {}, "json"
    istenen = {p[0] for p in parca}
    sonuc = {}
    for s in veri.get("satirlar", []) if isinstance(veri, dict) else []:
        no = s.get("no")
        tr = sade(BOSLUK.sub(" ", str(s.get("tr", ""))).strip()[:300])
        if no in istenen and tr:
            sonuc[no] = {
                "tr": tr,
                "spor": s.get("spor") if s.get("spor") in SPORLAR else "diger",
                "lig": lig_duzelt(BOSLUK.sub(" ", str(s.get("lig", ""))).strip()[:80], s.get("spor")),
                "ev": sade(BOSLUK.sub(" ", str(s.get("ev", ""))).strip()[:80]),
                "dep": sade(BOSLUK.sub(" ", str(s.get("dep", ""))).strip()[:80]),
                "canli": s.get("canli") if s.get("canli") in ("canli", "tekrar") else "belirsiz",
            }
    return sonuc, None


def isle(ozetler, okunan, surum, durum, onbellek, gun):
    """Bir istegin sonucunu onbellege alir; cevabi gelmeyen metnin deneme sayisini artirir. -> alinan metin sayisi"""
    alinan = 0
    for no, o in enumerate(ozetler):
        deger = okunan.get(no)
        if deger is None:
            durum["basarisiz"][o] = [durum["basarisiz"].get(o, [0, gun])[0] + 1, gun]
            continue
        durum["basarisiz"].pop(o, None)
        if onbellek.get(o, {}).get("m", 1) > surum:
            continue                      # eski modelin gec gelen sonucu yenisinin ustune yazilmaz
        deger["g"], deger["m"] = gun, surum
        onbellek[o] = deger
        alinan += 1
    return alinan


def toplu_topla(istemci, durum, onbellek, gun, rapor):
    """Onceki calismalarda gonderilen toplu islerin biten sonuclarini onbellege alir."""
    kalan = []
    for is_ in durum.get("toplu", []):
        model, surum = is_.get("model", ESKI_MODEL), is_.get("surum", 1)
        try:
            b = istemci.messages.batches.retrieve(is_["id"])
            if b.processing_status != "ended":
                yas = (simdi_ms() - is_.get("an", 0)) / SAAT
                if yas < 30:
                    kalan.append(is_)
                rapor.append("  toplu is %s: suruyor (%.1f saat)" % (is_["id"][-8:], yas))
                continue
            sayac = Sayac()
            for sonuc in istemci.messages.batches.results(is_["id"]):
                ozetler = is_["parcalar"].get(sonuc.custom_id)
                if ozetler is None:
                    continue
                tur = sonuc.result.type
                if tur != "succeeded":
                    sayac.neden(tur)
                    if tur == "errored":      # istek gecersiz sayildi: ayni metinler sonsuza dek yeniden gonderilmesin
                        isle(ozetler, {}, surum, durum, onbellek, gun)
                    continue
                mesaj = sonuc.result.message
                sayac.ekle(durum, mesaj.usage, True, model)
                okunan, neden = cevabi_oku(mesaj, [(i, "", "", "") for i in range(len(ozetler))])
                if neden:
                    sayac.neden(neden)
                sayac.metin += isle(ozetler, okunan, surum, durum, onbellek, gun)
            sayac.yaz("toplu is %s bitti (%s)" % (is_["id"][-8:], model), rapor)
        except Exception as hata:
            kalan.append(is_)
            rapor.append("  toplu is %s: okunamadi (%s)" % (is_["id"][-8:], type(hata).__name__))
    durum["toplu"] = kalan


def bekleyen_ozetler(durum):
    return {o for is_ in durum.get("toplu", []) for parca in is_["parcalar"].values() for o in parca}


def hemen_sor(istemci, parcalar, durum, onbellek, gun, rapor, baslik="hemen soruldu"):
    """parcalar: [[(ozet, kanal, baslik, aciklama)]]. Ilk istek tek basina gider (yonerge onbellege yazilir),
    kalanlar ayni anda en cok dort istek olarak. -> API'nin cevap verdigi istek sayisi"""
    def sor(parca):
        numarali = [(i, p[1], p[2], p[3]) for i, p in enumerate(parca)]
        try:
            mesaj = istemci.messages.create(**istek_govdesi(numarali))
            okunan, neden = cevabi_oku(mesaj, numarali)
            return parca, mesaj, okunan, neden, None
        except Exception as hata:
            return parca, None, {}, None, type(hata).__name__ + " " + str(getattr(hata, "status_code", ""))
    sayac, hatalar = Sayac(), {}
    sonuclar = [sor(parcalar[0])] if parcalar else []
    if len(parcalar) > 1:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as havuz:
            sonuclar += list(havuz.map(sor, parcalar[1:]))
    for parca, mesaj, okunan, neden, hata in sonuclar:
        if hata:                              # baglanti ya da sunucu hatasi: ucret yok, metinler sonra yeniden sorulur
            hatalar[hata] = hatalar.get(hata, 0) + 1
            continue
        sayac.ekle(durum, mesaj.usage, False, MODEL)
        if neden:
            sayac.neden(neden)
        sayac.metin += isle([p[0] for p in parca], okunan, SURUM, durum, onbellek, gun)
    sayac.yaz(baslik, rapor)
    for hata, sayi in sorted(hatalar.items()):
        rapor.append("    hata: %s (%d istek)" % (hata.strip(), sayi))
    return sayac.istek


def toplu_gonder(istemci, parcalar, ayrilan, durum, rapor):
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request
    istekler, kayit = [], {}
    for sira, parca in enumerate(parcalar):
        numarali = [(i, p[1], p[2], p[3]) for i, p in enumerate(parca)]
        kimlik = "p%04d" % sira
        istekler.append(Request(custom_id=kimlik, params=MessageCreateParamsNonStreaming(**istek_govdesi(numarali))))
        kayit[kimlik] = [p[0] for p in parca]
    try:
        b = istemci.messages.batches.create(requests=istekler)
        durum["toplu"].append({"id": b.id, "an": simdi_ms(), "parcalar": kayit,
                               "model": MODEL, "surum": SURUM, "ayrilan": ayrilan})
        rapor.append("  toplu is gonderildi: %d istek, %d metin, en cok %.2f dolar (sonucu sonraki calismada alinir)" % (
            len(istekler), sum(len(v) for v in kayit.values()), ayrilan / 1e6))
    except Exception as hata:
        rapor.append("  toplu is gonderilemedi: %s %s" % (type(hata).__name__, getattr(hata, "status_code", "")))


# ---------------------------------------------------------------- ana akis

def parcala(liste, basarisiz):
    """Metinleri isteklere boler: ilk kez sorulanlar PARCA'lik, cevabi daha once alinamayanlar daha kucuk isteklerle."""
    parcalar = []
    for deneme in sorted(PARCA_DENEME):
        grup = [p for p in liste if min(basarisiz.get(p[0], [0])[0], max(PARCA_DENEME)) == deneme]
        boy = PARCA_DENEME[deneme]
        parcalar += [grup[i:i + boy] for i in range(0, len(grup), boy)]
    return parcalar


def temiz(metin):
    return BOSLUK.sub(" ", metin).strip()


def yaz(katalog, rehber, onbellek, simdi):
    """-> (satir sayisi, islenmis satir, guncel surumle islenmis satir)"""
    satir_sayisi, islenmis, yeni_surum = 0, 0, 0
    tampon = io.StringIO()
    tampon.write("# Viewmosa dunya spor rehberi\t%s\n" % dt.datetime.fromtimestamp(simdi / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    tampon.write("# kimlik\tbaslangic (ms)\tbitis (ms)\tbaslik (TR)\tspor\tlig\tev\tdeplasman\tcanli\tozgun baslik\n")
    for kimlik, _, _ in katalog:
        for a, b, baslik, aciklama in rehber.get(kimlik, []):
            o = onbellek.get(ozet(baslik, aciklama))
            satir_sayisi += 1
            if o:
                islenmis += 1
                yeni_surum += 1 if guncel(o) else 0
                alanlar = (sade(o["tr"]), "" if o["spor"] == "yok" else o["spor"], lig_duzelt(o["lig"], o["spor"]),
                           sade(o["ev"]), sade(o["dep"]),
                           {"canli": "1", "tekrar": "0"}.get(o["canli"], ""), baslik)
            else:
                alanlar = (baslik, "", "", "", "", "", "")
            tampon.write("\t".join((kimlik, str(a), str(b)) + tuple(temiz(x) for x in alanlar)) + "\n")
    veri = tampon.getvalue().encode("utf-8")
    with open(CIKTI, "wb") as f:
        with gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as g:
            g.write(veri)
    return satir_sayisi, islenmis, yeni_surum


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY yok: yapay zeka adimi atlandi, hicbir dosya degismedi.")
        return 0
    import anthropic
    istemci = anthropic.Anthropic(max_retries=3, timeout=300.0)
    simdi = simdi_ms()
    gun = simdi // GUN
    rapor = ["Son calisma (UTC): " + dt.datetime.fromtimestamp(simdi / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"),
             "Model: %s (surum %d)" % (MODEL, SURUM), "", "Kaynaklar:"]
    katalog, rehber = rehberi_topla(simdi, rapor)
    onbellek = onbellek_oku()
    durum = ay_harcamasi(durum_oku(), simdi)
    rapor += ["", "Yapay zeka:"]
    toplu_topla(istemci, durum, onbellek, gun, rapor)

    # Islenecek, birbirinden farkli metinler. "yeni": hic islenmemis; "eski": onceki surumle (eski model) islenmis.
    bekleyen = bekleyen_ozetler(durum)
    basarisiz = durum["basarisiz"]
    yeni, eski, birakilan = {}, {}, 0
    for kimlik, _, ad in katalog:
        for a, b, baslik, aciklama in rehber.get(kimlik, []):
            o = ozet(baslik, aciklama)
            kayit = onbellek.get(o)
            if kayit is not None:
                kayit["g"] = gun
                if guncel(kayit):
                    continue
            if o in bekleyen:
                continue
            if basarisiz.get(o, [0])[0] >= EN_COK_DENEME:
                birakilan += 1
                continue
            hedef = yeni if kayit is None else eski
            if o not in hedef or a < hedef[o][0]:
                hedef[o] = (a, ad, baslik, aciklama)
    # Once yakinda baslayanlar. Hic islenmemis metin yakinda basliyorsa hemen sorulur; digerleri ve eski surumle
    # islenmis olanlar (ciktida eski sonuclari zaten gorunur) yari fiyatli toplu islemle gider.
    sirali = sorted(yeni.items(), key=lambda kv: kv[1][0])[:EN_COK]
    acil = [(o, v[1], v[2], v[3]) for o, v in sirali if v[0] < simdi + ACIL_SAAT * SAAT]
    sonra = [(o, v[1], v[2], v[3]) for o, v in sirali if v[0] >= simdi + ACIL_SAAT * SAAT]
    yenilenecek = sorted(eski.items(), key=lambda kv: kv[1][0])[:max(0, EN_COK - len(sirali))]
    sonra += [(o, v[1], v[2], v[3]) for o, v in yenilenecek]
    rapor.append("  rehberde %d kanal, %d farkli yeni metin (%d acil, %d toplu), eski surumden yenilenecek %d metin, onbellekte %d metin" % (
        len(rehber), len(yeni), len(acil), len(sonra) - len(yenilenecek), len(eski), len(onbellek)))
    if birakilan:
        rapor.append("  cevabi %d kez alinamadigi icin yeniden sorulmayan satir: %d" % (EN_COK_DENEME, birakilan))

    def sigdir(liste, toplu):
        """Ay sinirina sigan kadar parca; sigmayan sonraki aya ya da sinir yukseltilince kalir. -> (parcalar, ayrilan)"""
        parcalar, ayrilan, giden = [], 0, 0
        for parca in parcala(liste, basarisiz):
            bedel = en_kotu([p[2] + p[3] for p in parca], toplu)
            if durum["mikro"] + bekleyen_bedel(durum) + ayrilan + bedel > AYLIK_SINIR * 1e6:
                rapor.append("  aylik sinir (%.0f dolar) nedeniyle %d metin gonderilmedi" % (AYLIK_SINIR, len(liste) - giden))
                break
            ayrilan += bedel
            giden += len(parca)
            parcalar.append(parca)
        return parcalar, ayrilan

    cevaplanan = None
    parcalar, _ = sigdir(acil, False)
    if parcalar:
        cevaplanan = hemen_sor(istemci, parcalar, durum, onbellek, gun, rapor)
    if cevaplanan is None and len(sonra) >= ON_DENEME * PARCA:
        # Buyuk bir toplu is gonderilmeden once tek istek hemen sorulur: API bu istegi kabul etmiyorsa
        # yuzlerce istek bosuna kuyruga girmez.
        parcalar, _ = sigdir(sonra[:PARCA], False)
        if parcalar:
            cevaplanan = hemen_sor(istemci, parcalar, durum, onbellek, gun, rapor, "on deneme (hemen)")
            sonra = sonra[PARCA:]
    if cevaplanan == 0:
        rapor.append("  toplu is gonderilmedi: hemen sorulan isteklerin hicbiri cevap almadi")
    else:
        parcalar, ayrilan = sigdir(sonra, True)
        if parcalar:
            toplu_gonder(istemci, parcalar, ayrilan, durum, rapor)

    # Uzun suredir gorulmeyen metinler onbellekten, eski basarisizlik kayitlari durumdan cikar
    for o in [o for o, v in onbellek.items() if gun - v.get("g", gun) > ONBELLEK_GUN]:
        del onbellek[o]
    for o in [o for o, v in basarisiz.items() if gun - v[1] > ONBELLEK_GUN]:
        del basarisiz[o]
    satir_sayisi, islenmis, yeni_surum = yaz(katalog, rehber, onbellek, simdi)
    rapor += ["", "Cikti: spor-dunya.tsv.gz  %d kanal, %d satir, %d satir islenmis (%%%d), bunlarin %d tanesi guncel surumle" % (
        len(rehber), satir_sayisi, islenmis, 100 * islenmis // max(1, satir_sayisi), yeni_surum),
        "Bu ay: %.2f dolar, %d istek, girdi %d, cikti %d belirtec (sinir %.0f dolar; bekleyen toplu isler icin ayrilan %.2f dolar)" % (
            durum["mikro"] / 1e6, durum["istek"], durum["girdi"], durum["cikti"], AYLIK_SINIR, bekleyen_bedel(durum) / 1e6)]
    with open(ONBELLEK, "wb") as f:
        with gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as g:
            g.write(json.dumps(onbellek, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    with open(DURUM_JSON, "w", encoding="utf-8") as f:
        json.dump(durum, f, ensure_ascii=False, sort_keys=True, indent=1)
    with open(DURUM_TXT, "w", encoding="utf-8") as f:
        f.write("\n".join(rapor) + "\n")
    print("\n".join(rapor))
    return 0


if __name__ == "__main__":
    sys.exit(main())
