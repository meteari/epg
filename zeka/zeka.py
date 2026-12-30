#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Yabanci spor kanallarinin rehberini okur, satirlari Claude (Haiku 5.5) ile Turkcelestirir ve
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
  - Ay ici harcama zeka/durum.json'da sayilir; ZEKA_AYLIK_SINIR (10 dolar) asilacaksa istek gonderilmez.
  - Bir calismada en cok ZEKA_EN_COK (4000) yeni metin islenir.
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
import urllib.request
import xml.etree.ElementTree as ET

KLASOR = os.path.dirname(os.path.abspath(__file__))
KOK = os.path.dirname(KLASOR)
KANALLAR = os.path.join(KLASOR, "kanallar.tsv")
ONBELLEK = os.path.join(KLASOR, "onbellek.json.gz")
DURUM_JSON = os.path.join(KLASOR, "durum.json")
DURUM_TXT = os.path.join(KLASOR, "durum.txt")
CIKTI = os.path.join(KOK, "spor-dunya.tsv.gz")

MODEL = "claude-haiku-5-5"
# Dolar / milyon belirtec (Anthropic fiyat sayfasi, 30 Aralik 2026): girdi, cikti. Toplu islem yari fiyat.
FIYAT = (0.10, 0.50)
AYLIK_SINIR = float(os.environ.get("ZEKA_AYLIK_SINIR", "10"))
EN_COK = int(os.environ.get("ZEKA_EN_COK", "4000"))
ACIL_SAAT = float(os.environ.get("ZEKA_ACIL_SAAT", "8"))
PENCERE_GERI = 2 * 3600_000
PENCERE_ILERI = int(float(os.environ.get("ZEKA_ILERI_SAAT", "48")) * 3600_000)
PARCA = 40            # bir istekteki satir sayisi
EN_COK_CIKTI = 12000  # bir istegin cevap siniri (dusunme payi dahil)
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
YONERGE = """Bir TV rehberi editörüsün. Sana yabancı spor kanallarının yayın akışından satırlar verilir: her satırda bir numara, kanalın adı, yayının başlığı ve varsa kısa açıklaması vardır. Satırlar Yunanca, Sırpça, Hırvatça, Arapça, Almanca, İtalyanca, Fransızca ya da İngilizce olabilir. Bu satırları Türkiye'deki bir izleyicinin TV'sinde gösterilecek biçime getiriyorsun; çıktıyı bir uygulama okur.

Her satır için:
- no: satırın numarası, değiştirmeden.
- tr: başlığın doğal Türkçesi, TV rehberi diliyle ve kısa. Takım, sporcu, turnuva ve program özel adlarını çevirme; Latin harfli değillerse Türkiye'de bilinen Latin yazımıyla yaz ("Ολυμπιακός - ΠΑΟΚ" için "Olympiakos - PAOK", "Црвена звезда" için "Kızılyıldız"). Karşılaşmalarda "Ev sahibi - Deplasman" biçimini koru. Başlık zaten Türkçe ya da yalnız özel adsa olduğu gibi bırak. Başlıkta olmayan bir bilgi ekleme.
- spor: yayının spor dalı, verilen listeden. Bir karşılaşma ya da yarış değil de haber, magazin, stüdyo, belgesel gibi bir programsa ve dalı belli değilse "diger"; spor yayını hiç değilse "yok".
- lig: yarışma ya da turnuvanın Türkiye'de bilinen adı ("Premier Lig", "Şampiyonlar Ligi", "Yunanistan Süper Ligi", "NBA", "Formula 1"). Metinden anlaşılmıyorsa boş bırak, tahmin etme.
- ev, dep: karşılaşmanın iki tarafı, Türkiye'de bilinen Latin yazımıyla. Karşılaşma değilse ya da taraflar yazmıyorsa ikisini de boş bırak.
- canli: metin yayının canlı olduğunu açıkça söylüyorsa "canli" (LIVE, DIRECT, EN DIRECT, DIRETTA, ΖΩΝΤΑΝΑ, UŽIVO, مباشر gibi işaretler). Tekrar, bant yayın ya da özet olduğunu söylüyorsa "tekrar" (replay, repeat, highlights, snimak, repriza, μαγνητοσκοπημένο, özet, (R) gibi). İkisi de yazmıyorsa "belirsiz". Uygulama bu alana güvenerek "canlı" rozeti gösterir; bu yüzden yalnız metinde yazana bak, maç olduğu için canlı sayma.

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
    return durum


def ucret(kullanim, toplu):
    carpan = 0.5 if toplu else 1.0
    girdi = getattr(kullanim, "input_tokens", 0) or 0
    girdi += (getattr(kullanim, "cache_creation_input_tokens", 0) or 0) * 1.25
    girdi += (getattr(kullanim, "cache_read_input_tokens", 0) or 0) * 0.1
    cikti = getattr(kullanim, "output_tokens", 0) or 0
    return int((girdi * FIYAT[0] + cikti * FIYAT[1]) * carpan + 0.999)   # milyonda bir dolar


def en_kotu(parca, toplu):
    """Bir istegin en pahali hali: istek gonderilmeden once ay sinirina sigip sigmadigina bununla bakilir."""
    girdi = len(YONERGE) / 2.5 + sum(len(s) for s in parca) / 2.0 + 400
    return int((girdi * FIYAT[0] + EN_COK_CIKTI * FIYAT[1]) * (0.5 if toplu else 1.0) + 0.999)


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
        system=YONERGE,
        messages=[{"role": "user", "content": "Satirlar (numara | kanal | baslik | aciklama):\n" + "\n".join(satirlar)}],
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": SEMA}},
    )


def cevabi_oku(mesaj, parca):
    """-> {no: sonuc}; bicim bozuksa ya da cevap yarim kaldiysa bos sozluk (o satirlar sonraki calismada yeniden sorulur)."""
    if getattr(mesaj, "stop_reason", None) != "end_turn":
        return {}
    metin = ""
    for blok in mesaj.content:
        if getattr(blok, "type", "") == "text":
            metin = blok.text
    try:
        veri = json.loads(metin)
    except ValueError:
        return {}
    istenen = {p[0] for p in parca}
    sonuc = {}
    for s in veri.get("satirlar", []):
        no = s.get("no")
        tr = BOSLUK.sub(" ", str(s.get("tr", ""))).strip()[:300]
        if no in istenen and tr:
            sonuc[no] = {
                "tr": tr,
                "spor": s.get("spor") if s.get("spor") in SPORLAR else "diger",
                "lig": BOSLUK.sub(" ", str(s.get("lig", ""))).strip()[:80],
                "ev": BOSLUK.sub(" ", str(s.get("ev", ""))).strip()[:80],
                "dep": BOSLUK.sub(" ", str(s.get("dep", ""))).strip()[:80],
                "canli": s.get("canli") if s.get("canli") in ("canli", "tekrar") else "belirsiz",
            }
    return sonuc


def toplu_topla(istemci, durum, onbellek, gun, rapor):
    """Onceki calismalarda gonderilen toplu islerin biten sonuclarini onbellege alir."""
    kalan = []
    for is_ in durum.get("toplu", []):
        try:
            b = istemci.messages.batches.retrieve(is_["id"])
            if b.processing_status != "ended":
                yas = (simdi_ms() - is_.get("an", 0)) / SAAT
                if yas < 30:
                    kalan.append(is_)
                rapor.append("  toplu is %s: suruyor (%.1f saat)" % (is_["id"][-8:], yas))
                continue
            alinan = 0
            for sonuc in istemci.messages.batches.results(is_["id"]):
                parca = is_["parcalar"].get(sonuc.custom_id)
                if parca is None or sonuc.result.type != "succeeded":
                    continue
                mesaj = sonuc.result.message
                durum["mikro"] += ucret(mesaj.usage, True)
                durum["istek"] += 1
                okunan = cevabi_oku(mesaj, [(i, "", "", "") for i in range(len(parca))])
                for no, deger in okunan.items():
                    deger["g"] = gun
                    onbellek[parca[no]] = deger
                    alinan += 1
            rapor.append("  toplu is %s: bitti, %d metin alindi" % (is_["id"][-8:], alinan))
        except Exception as hata:
            kalan.append(is_)
            rapor.append("  toplu is %s: okunamadi (%s)" % (is_["id"][-8:], type(hata).__name__))
    durum["toplu"] = kalan


def bekleyen_ozetler(durum):
    return {o for is_ in durum.get("toplu", []) for parca in is_["parcalar"].values() for o in parca}


def hemen_sor(istemci, parcalar, durum, onbellek, gun, rapor):
    """parcalar: [[(ozet, kanal, baslik, aciklama)]]; ayni anda en cok dort istek."""
    def sor(parca):
        numarali = [(i, p[1], p[2], p[3]) for i, p in enumerate(parca)]
        try:
            mesaj = istemci.messages.create(**istek_govdesi(numarali))
            return parca, mesaj, cevabi_oku(mesaj, numarali), None
        except Exception as hata:
            return parca, None, {}, type(hata).__name__ + " " + str(getattr(hata, "status_code", ""))
    alinan, hatalar = 0, {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as havuz:
        for parca, mesaj, okunan, hata in havuz.map(sor, parcalar):
            if mesaj is not None:
                durum["mikro"] += ucret(mesaj.usage, False)
                durum["istek"] += 1
            if hata:
                hatalar[hata] = hatalar.get(hata, 0) + 1
            for no, deger in okunan.items():
                deger["g"] = gun
                onbellek[parca[no][0]] = deger
                alinan += 1
    rapor.append("  hemen soruldu: %d istek, %d metin alindi" % (len(parcalar), alinan))
    for hata, sayi in sorted(hatalar.items()):
        rapor.append("  hata: %s (%d istek)" % (hata.strip(), sayi))


def toplu_gonder(istemci, parcalar, durum, rapor):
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
        durum.setdefault("toplu", []).append({"id": b.id, "an": simdi_ms(), "parcalar": kayit})
        rapor.append("  toplu is gonderildi: %d istek, %d metin (sonucu sonraki calismada alinir)" % (
            len(istekler), sum(len(v) for v in kayit.values())))
    except Exception as hata:
        rapor.append("  toplu is gonderilemedi: %s %s" % (type(hata).__name__, getattr(hata, "status_code", "")))


# ---------------------------------------------------------------- ana akis

def temiz(metin):
    return BOSLUK.sub(" ", metin).strip()


def yaz(katalog, rehber, onbellek, simdi):
    adlar = {k: ad for k, _, ad in katalog}
    satir_sayisi, islenmis = 0, 0
    tampon = io.StringIO()
    tampon.write("# Viewmosa dunya spor rehberi\t%s\n" % dt.datetime.fromtimestamp(simdi / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"))
    tampon.write("# kimlik\tbaslangic (ms)\tbitis (ms)\tbaslik (TR)\tspor\tlig\tev\tdeplasman\tcanli\tozgun baslik\n")
    for kimlik, _, _ in katalog:
        for a, b, baslik, aciklama in rehber.get(kimlik, []):
            o = onbellek.get(ozet(baslik, aciklama))
            satir_sayisi += 1
            if o:
                islenmis += 1
                alanlar = (o["tr"], "" if o["spor"] == "yok" else o["spor"], o["lig"], o["ev"], o["dep"],
                           {"canli": "1", "tekrar": "0"}.get(o["canli"], ""), baslik)
            else:
                alanlar = (baslik, "", "", "", "", "", "")
            tampon.write("\t".join((kimlik, str(a), str(b)) + tuple(temiz(x) for x in alanlar)) + "\n")
    veri = tampon.getvalue().encode("utf-8")
    with open(CIKTI, "wb") as f:
        with gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as g:
            g.write(veri)
    return satir_sayisi, islenmis, len(adlar)


def main():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY yok: yapay zeka adimi atlandi, hicbir dosya degismedi.")
        return 0
    import anthropic
    istemci = anthropic.Anthropic(max_retries=3, timeout=180.0)
    simdi = simdi_ms()
    gun = simdi // GUN
    rapor = ["Son calisma (UTC): " + dt.datetime.fromtimestamp(simdi / 1000, dt.timezone.utc).strftime("%Y-%m-%d %H:%M"), "", "Kaynaklar:"]
    katalog, rehber = rehberi_topla(simdi, rapor)
    onbellek = onbellek_oku()
    durum = ay_harcamasi(durum_oku(), simdi)
    rapor += ["", "Yapay zeka:"]
    toplu_topla(istemci, durum, onbellek, gun, rapor)

    # Islenmemis, birbirinden farkli metinler: once yakinda baslayanlar
    bekleyen = bekleyen_ozetler(durum)
    yeni = {}
    for kimlik, _, ad in katalog:
        for a, b, baslik, aciklama in rehber.get(kimlik, []):
            o = ozet(baslik, aciklama)
            if o in onbellek:
                onbellek[o]["g"] = gun
            elif o not in bekleyen and (o not in yeni or a < yeni[o][0]):
                yeni[o] = (a, ad, baslik, aciklama)
    sirali = sorted(yeni.items(), key=lambda kv: kv[1][0])[:EN_COK]
    acil = [(o, v[1], v[2], v[3]) for o, v in sirali if v[0] < simdi + ACIL_SAAT * SAAT]
    sonra = [(o, v[1], v[2], v[3]) for o, v in sirali if v[0] >= simdi + ACIL_SAAT * SAAT]
    rapor.append("  rehberde %d kanal, %d farkli yeni metin (%d acil, %d toplu), onbellekte %d metin" % (
        len(rehber), len(yeni), len(acil), len(sonra), len(onbellek)))

    def sigdir(liste, toplu):
        """Ay sinirina sigan kadar parca; sigmayan sonraki aya ya da sinir yukseltilince kalir."""
        parcalar, ayrilan = [], 0
        for i in range(0, len(liste), PARCA):
            parca = liste[i:i + PARCA]
            bedel = en_kotu([p[2] + p[3] for p in parca], toplu)
            if durum["mikro"] + ayrilan + bedel > AYLIK_SINIR * 1e6:
                rapor.append("  aylik sinir (%.0f dolar) nedeniyle %d metin gonderilmedi" % (AYLIK_SINIR, len(liste) - i))
                break
            ayrilan += bedel
            parcalar.append(parca)
        return parcalar

    parcalar = sigdir(acil, False)
    if parcalar:
        hemen_sor(istemci, parcalar, durum, onbellek, gun, rapor)
    parcalar = sigdir(sonra, True)
    if parcalar:
        toplu_gonder(istemci, parcalar, durum, rapor)

    # Uzun suredir gorulmeyen metinler onbellekten cikar
    for o in [o for o, v in onbellek.items() if gun - v.get("g", gun) > ONBELLEK_GUN]:
        del onbellek[o]
    satir_sayisi, islenmis, _ = yaz(katalog, rehber, onbellek, simdi)
    rapor += ["", "Cikti: spor-dunya.tsv.gz  %d kanal, %d satir, %d satir islenmis (%%%d)" % (
        len(rehber), satir_sayisi, islenmis, 100 * islenmis // max(1, satir_sayisi)),
        "Bu ay: %.2f dolar, %d istek (sinir %.0f dolar)" % (durum["mikro"] / 1e6, durum["istek"], AYLIK_SINIR)]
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
