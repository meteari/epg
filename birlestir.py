#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Iki XMLTV kaynagindan ve bir web sayfasindan yalniz secili 8 kanali alir, tek dosyada birlestirir.
S Sport Plus yayinlari sporekrani.com'daki kanal sayfasindan okunur ve ayrica numarali
S Sport Plus kanallarinin (1, 2, 3 ...) hepsine yazilir.

Cikti: epg.xml, epg.xml.gz ve durum.txt (bu betigin yanina yazilir).
Yalniz Python 3 standart kutuphanesini kullanir.

Bir kaynak o gun acilmazsa ya da bir kanal icin bos gelirse, o kanalin
onceki ciktidaki satirlari korunur; boylece dosya bosalmaz.
"""
import copy
import datetime as dt
import gzip
import html
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET

# Hangi kaynaktan hangi kanal alinacak: kaynak kimligi -> gorunen ad
KAYNAKLAR = [
    {
        "ad": "open-epg Turkiye",
        "adres": "https://www.open-epg.com/files/turkey.xml.gz",
        "kanallar": {
            "SporSmart.tr": "Smart Spor",
            "SporSmart2.tr": "Smart Spor 2",
            "SSport.tr": "S Sport",
            "SSport2.tr": "S Sport 2",
            "TabiiSpor.tr": "tabii Spor",
        },
    },
    {
        "ad": "epgx.net",
        "adres": "https://epgx.net/epg.xml.gz",
        "kanallar": {
            "idman": "İdman TV",
            "kazsport": "Qazsport",
        },
    },
    {
        # XMLTV dosyasi degil, web sayfasi: sporekrani_oku() ile okunur.
        "ad": "sporekrani S Sport Plus",
        "tur": "sporekrani",
        "adres": "https://www.sporekrani.com/home/channel/s-sport-plus",
        "kanallar": {
            "S.Sport.Plus.tr": "S Sport Plus",
        },
    },
]

# Tek kanallik bir akisi, ayni adla baslayan numarali kanallara da yazar.
# Kaynakta S Sport Plus icin tek liste var, hangi yayinin hangi numarada oldugu yazmiyor.
# Listedeki S Sport Plus 1, 2, 3 ... kanallarinin hepsi ayni akisi gostersin diye
# her numaraya ayri bir kanal kaydi acilir.
COGALT = {
    "S.Sport.Plus.tr": {
        "ilk": 1,
        "son": 10,  # listende 10'dan buyuk numara varsa bu sayiyi buyut
        "kimlik": "S.Sport.Plus.{n}.tr",
        "adlar": ["S Sport Plus {n}", "S Sport+ {n}", "SSport Plus {n}", "S Sport Plus {n} HD"],
    },
}

# Kanal adinin baska yazilislari: uygulama kanali ada gore esliyorsa ise yarar.
EK_ADLAR = {
    "SporSmart.tr": ["Smart Spor 1", "Spor Smart"],
    "SporSmart2.tr": ["Spor Smart 2"],
    "SSport.tr": ["S Sport 1"],
    "TabiiSpor.tr": ["Tabii Spor"],
    "idman": ["Idman TV", "İdman", "Idman"],
    "kazsport": ["QazSport", "Kazsport", "Qazsport TV"],
    "S.Sport.Plus.tr": ["S Sport+", "SSport Plus"],
}

KLASOR = os.path.dirname(os.path.abspath(__file__))
CIKTI = os.path.join(KLASOR, "epg.xml")
CIKTI_GZ = CIKTI + ".gz"
DURUM = os.path.join(KLASOR, "durum.txt")

# Deneme icin: bu degisken bir klasor gosterirse dosyalar internetten degil oradan okunur.
# Dosya adi adresin son parcasidir (sporekrani sayfasi icin: s-sport-plus).
YEREL_KLASOR = os.environ.get("EPG_YEREL_KLASOR", "")
ESKI_SATIR_GUN = 1  # onceki ciktidan tasinan satirlarda bundan eski olanlar atilir

# --- sporekrani.com sayfasi ---
# Sayfadaki saatler Turkiye saatidir; Turkiye yil boyu UTC+3'tur.
TR_SAATI = dt.timezone(dt.timedelta(hours=3))

# Sayfa yalniz baslangic saatini verir, bitis saati yoktur. Bitis icin spora gore asagidaki
# tahmini sure (dakika) kullanilir; bir sonraki yayin daha erken basliyorsa satir orada biter.
# Ilk sayi mac icin, ikinci sayi mac olmayan yayin (seans, yaris gunu, toplu yayin) icindir.
SPOR_SURE = {
    "futbol": (120, 120),
    "futsal": (100, 100),
    "basketbol": (135, 135),
    "voleybol": (120, 120),
    "hentbol": (100, 100),
    "amerikan futbolu": (210, 210),
    "beyzbol": (180, 180),
    "buz hokeyi": (150, 150),
    "rugby": (120, 120),
    "avustralya futbolu": (150, 150),
    "kriket": (240, 240),
    "tenis": (150, 240),
    "masa tenisi": (60, 180),
    "badminton": (60, 180),
    "padel": (90, 180),
    "dart": (60, 240),
    "snooker": (180, 240),
    "bilardo": (120, 180),
    "boks": (180, 240),
    "dovus sporlari": (240, 240),
    "gures": (180, 180),
    "motor sporlari": (120, 120),
    "motosiklet": (90, 90),
    "bisiklet": (180, 180),
    "golf": (240, 240),
    "atletizm": (180, 180),
    "yuzme": (150, 150),
}
VARSAYILAN_SURE = (120, 180)
PROGRAM_SURE = 60
# Bu basliklar spor dali degil, studyo programi ya da belgeseldir.
PROGRAM_SPORLARI = ("programlar", "belgesel")


def indir(adres):
    """Kaynagi gecici bir dosyaya indirir, yolunu dondurur."""
    if YEREL_KLASOR:
        yol = os.path.join(YEREL_KLASOR, os.path.basename(adres))
        if not os.path.exists(yol):
            raise FileNotFoundError(yol)
        return yol, False
    istek = urllib.request.Request(adres, headers={"User-Agent": "Mozilla/5.0 (compatible; epg-birlestir/1.0)"})
    gecici = tempfile.NamedTemporaryFile(delete=False, suffix=".indirilen")
    with urllib.request.urlopen(istek, timeout=180) as yanit, gecici:
        shutil.copyfileobj(yanit, gecici)
    return gecici.name, True


def ac(yol):
    """Dosya gzip ise acarak, degilse dogrudan okur."""
    with open(yol, "rb") as f:
        bas = f.read(2)
    if bas == b"\x1f\x8b":
        return gzip.open(yol, "rb")
    return open(yol, "rb")


def oku(yol, istenen):
    """XMLTV dosyasini akis halinde okur; yalniz istenen kanallari tutar."""
    kanallar = {}
    programlar = {k: [] for k in istenen}
    with ac(yol) as akis:
        kok = None
        for olay, eleman in ET.iterparse(akis, events=("start", "end")):
            if olay == "start":
                if kok is None:
                    kok = eleman
                continue
            if eleman.tag == "channel":
                kimlik = eleman.get("id")
                if kimlik in istenen:
                    kanallar[kimlik] = copy.deepcopy(eleman)
                kok.clear()
            elif eleman.tag == "programme":
                kimlik = eleman.get("channel")
                if kimlik in istenen:
                    programlar[kimlik].append(copy.deepcopy(eleman))
                kok.clear()
    return kanallar, programlar


def duz(metin):
    """Metindeki HTML kodlarini cozer, fazla bosluklari atar."""
    if not isinstance(metin, str):
        return ""
    return " ".join(html.unescape(metin).split())


def sade(metin):
    """Karsilastirma icin: kucuk harf, Turkce harfler sade karsiliklariyla."""
    metin = duz(metin).replace("İ", "i").replace("I", "i").lower()
    return metin.translate(str.maketrans("çğıöşüâîû", "cgiosuaiu"))


def yayin_kur(sira, baslangic, ad, ev, dep, lig, spor, mac):
    """Sayfadaki bir yayini, rehber satirinda kullanilacak baslik ve etiketle dondurur."""
    program = sade(spor) in PROGRAM_SPORLARI
    if ev and dep:
        baslik = ev + " – " + dep
    elif mac and ad.count(" - ") == 1:
        baslik = ad.replace(" - ", " – ")
    else:
        baslik = ad
    etiket = lig or spor
    # "Yayin 15" gibi tek basina anlasilmayan adlarin basina organizasyon yazilir.
    if not mac and not program and lig and sade(lig) not in sade(ad):
        baslik = lig + ": " + ad
        etiket = spor
    if program:
        sure = PROGRAM_SURE
    else:
        sure = SPOR_SURE.get(sade(spor), VARSAYILAN_SURE)[0 if mac else 1]
    return {"sira": sira, "baslangic": baslangic, "baslik": baslik, "etiket": etiket,
            "mac": mac, "sure": sure}


def sporekrani_veriden(metin):
    """Yayinlari sayfaya gomulu veri blogundan (window.__INITIAL_STATE__) okur."""
    isaret = "window.__INITIAL_STATE__"
    yer = metin.find(isaret)
    if yer < 0:
        return []
    yer = metin.find("{", yer + len(isaret))
    if yer < 0:
        return []
    try:
        veri, _ = json.JSONDecoder().raw_decode(metin, yer)
        satirlar = veri["common"]["eventRows"]
    except (ValueError, KeyError, TypeError):
        return []
    yayinlar = []
    for s in satirlar if isinstance(satirlar, list) else []:
        if not isinstance(s, dict):
            continue
        try:
            baslangic = dt.datetime.strptime(
                str(s.get("date_time") or "")[:19].replace("T", " "), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        ad, ev, dep = duz(s.get("name")), duz(s.get("home_name")), duz(s.get("away_name"))
        if not ad and ev and dep:
            ad = ev + " - " + dep
        if not ad:
            continue
        # Sayfa, lig adinin yanina varsa ek bilgiyi (post_fix) de yazar.
        lig = duz("%s %s" % (duz(s.get("league_name")), duz(s.get("post_fix"))))
        mac = bool(ev and dep) or s.get("event_type_name") == "match"
        yayinlar.append(yayin_kur(len(yayinlar), baslangic.replace(tzinfo=TR_SAATI),
                                  ad, ev, dep, lig, duz(s.get("sport_name")), mac))
    return yayinlar


BAGLANTI = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.S)
MAC_ADRESI = re.compile(r"""href=["']?/home/match/\d+/(\d{4})/(\d{1,2})/(\d{1,2})/""")
SAAT = re.compile(r"""event-list__time["\s][^>]*>\s*(\d{1,2}):(\d{2})\s*<""")
AD = re.compile(r"""event-list__name["\s][^>]*>([^<]*)<""")
LIG = re.compile(r"""event-list__league["\s][^>]*>([^<]*)<""")
SPOR_RESMI = re.compile(r"<img\b[^>]*event-list__sport-icon[^>]*>")
RESIM_ADI = re.compile(r'\balt="([^"]*)"')


def sporekrani_satirlardan(metin):
    """Yayinlari sayfanin gorunen satirlarindan okur; veri blogu bulunamazsa kullanilir."""
    yayinlar = []
    for ozellik, ic in BAGLANTI.findall(metin):
        tarih = MAC_ADRESI.search(ozellik)
        saat, ad = SAAT.search(ic), AD.search(ic)
        if "event-list__row" not in ozellik or not (tarih and saat and ad):
            continue
        try:
            baslangic = dt.datetime(int(tarih.group(1)), int(tarih.group(2)), int(tarih.group(3)),
                                    int(saat.group(1)), int(saat.group(2)), tzinfo=TR_SAATI)
        except ValueError:
            continue
        ad = duz(ad.group(1))
        if not ad:
            continue
        lig, resim = LIG.search(ic), SPOR_RESMI.search(ic)
        spor = RESIM_ADI.search(resim.group(0)) if resim else None
        yayinlar.append(yayin_kur(len(yayinlar), baslangic, ad, "", "",
                                  duz(lig.group(1)) if lig else "",
                                  duz(spor.group(1)) if spor else "", ad.count(" - ") == 1))
    return yayinlar


def xmltv_zamani(t):
    return t.strftime("%Y%m%d%H%M%S %z")


def etiketli(yayin):
    """Aciklamada baska bir yayini anmak icin: baslik (lig)."""
    if yayin["etiket"] and sade(yayin["etiket"]) != sade(yayin["baslik"]):
        return yayin["baslik"] + " (" + yayin["etiket"] + ")"
    return yayin["baslik"]


def sporekrani_oku(yol, istenen):
    """sporekrani.com kanal sayfasini rehber satirlarina cevirir.

    Sayfa bir platformun ayni anda yayinladigi maclari tek liste halinde verir. Rehberde bir
    kanalin ayni anda tek satiri olabildigi icin her baslangic saatine tek satir yazilir:
    baslikta o saatteki ilk mac durur, ayni saatte baslayan digerleri aciklamaya
    "Ayni saatte: ...", daha once baslayip tahmini suresi dolmamis olanlar "Devam eden: ..."
    diye eklenir. Satir, tahmini sure dolunca ya da bir sonraki yayin baslayinca biter.
    """
    with ac(yol) as akis:
        metin = akis.read().decode("utf-8", "replace")
    yayinlar, nereden = sporekrani_veriden(metin), "sayfa verisinden"
    if not yayinlar:
        yayinlar, nereden = sporekrani_satirlardan(metin), "sayfa satirlarindan"
    if not yayinlar:
        raise ValueError("sayfada yayin bulunamadi")
    yayinlar.sort(key=lambda y: (y["baslangic"], y["sira"]))

    satirlar = []
    i = 0
    while i < len(yayinlar):
        j = i + 1
        while j < len(yayinlar) and yayinlar[j]["baslangic"] == yayinlar[i]["baslangic"]:
            j += 1
        grup = yayinlar[i:j]
        ana = next((y for y in grup if y["mac"]), grup[0])
        bitis = ana["baslangic"] + dt.timedelta(minutes=max(y["sure"] for y in grup))
        if j < len(yayinlar):
            bitis = min(bitis, yayinlar[j]["baslangic"])
        yaninda, suren = [], []
        for y in grup:
            if y is not ana and sade(y["baslik"]) != sade(ana["baslik"]) and etiketli(y) not in yaninda:
                yaninda.append(etiketli(y))
        for y in yayinlar[:i]:
            if (y["baslangic"] + dt.timedelta(minutes=y["sure"]) > ana["baslangic"]
                    and etiketli(y) not in yaninda + suren):
                suren.append(etiketli(y))
        parcalar = [ana["etiket"] + "."] if ana["etiket"] else []
        if yaninda:
            parcalar.append("Aynı saatte: " + "; ".join(yaninda) + ".")
        if suren:
            parcalar.append("Devam eden: " + "; ".join(suren) + ".")
        satirlar.append((ana["baslangic"], bitis, ana["baslik"], " ".join(parcalar)))
        i = j

    programlar = {}
    for kimlik in istenen:
        programlar[kimlik] = []
        for baslangic, bitis, baslik, aciklama in satirlar:
            p = ET.Element("programme", {"start": xmltv_zamani(baslangic),
                                         "stop": xmltv_zamani(bitis), "channel": kimlik})
            ET.SubElement(p, "title", {"lang": "tr"}).text = baslik
            if aciklama:
                ET.SubElement(p, "desc", {"lang": "tr"}).text = aciklama
            ET.SubElement(p, "category", {"lang": "tr"}).text = "Sport"
            programlar[kimlik].append(p)
    bilgi = "%d yayin, %d satir, %s" % (len(yayinlar), len(satirlar), nereden)
    return {}, programlar, bilgi


def zaman(metin):
    """XMLTV zamanini (YYYYMMDDHHMMSS +0300) UTC tarih-saate cevirir."""
    if not metin:
        return None
    parca = metin.strip().split()
    try:
        t = dt.datetime.strptime(parca[0][:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    fark = dt.timedelta(0)
    if len(parca) > 1 and len(parca[1]) >= 5 and parca[1][0] in "+-":
        try:
            isaret = 1 if parca[1][0] == "+" else -1
            fark = isaret * dt.timedelta(hours=int(parca[1][1:3]), minutes=int(parca[1][3:5]))
        except ValueError:
            fark = dt.timedelta(0)
    return (t - fark).replace(tzinfo=dt.timezone.utc)


def onceki_cikti():
    """Varsa onceki epg.xml dosyasindaki satirlari kanal kanal dondurur."""
    programlar = {}
    if not os.path.exists(CIKTI):
        return programlar
    try:
        kok = ET.parse(CIKTI).getroot()
    except ET.ParseError:
        return programlar
    for p in kok.findall("programme"):
        programlar.setdefault(p.get("channel"), []).append(p)
    return programlar


def temizle(eleman):
    """Girinti icin eski bosluklari siler."""
    eleman.tail = None
    if eleman.text is not None and not eleman.text.strip():
        eleman.text = None
    for alt in eleman:
        temizle(alt)


def kanal_ekle(tv, kimlik, adlar, kaynak_kanal=None):
    """Ciktiya bir kanal kaydi ekler; ayni ad iki kez yazilmaz."""
    kanal = ET.SubElement(tv, "channel", {"id": kimlik})
    yazilan = set()
    for ad in adlar:
        if ad and ad not in yazilan:
            ET.SubElement(kanal, "display-name").text = ad
            yazilan.add(ad)
    if kaynak_kanal is not None:
        for dn in kaynak_kanal.findall("display-name"):
            ad = (dn.text or "").strip()
            if ad and ad not in yazilan:
                kanal.append(copy.deepcopy(dn))
                yazilan.add(ad)
        ikon = kaynak_kanal.find("icon")
        if ikon is not None:
            kanal.append(copy.deepcopy(ikon))
    return kanal


def kopyala(satirlar, yeni_kimlik):
    """Satirlarin baska bir kanal kimligiyle kopyasini verir."""
    kopyalar = []
    for p in satirlar:
        k = copy.deepcopy(p)
        k.set("channel", yeni_kimlik)
        kopyalar.append(k)
    return kopyalar


def main():
    simdi = dt.datetime.now(dt.timezone.utc)
    eski = onceki_cikti()
    tv = ET.Element("tv", {"generator-info-name": "epg-birlestir"})
    tum_programlar = []
    rapor = ["Son calisma (UTC): " + simdi.strftime("%Y-%m-%d %H:%M"), ""]
    yeni_satir = 0
    kopya_kanal = 0

    for kaynak in KAYNAKLAR:
        istenen = kaynak["kanallar"]
        kanallar, programlar, hata, bilgi = {}, {k: [] for k in istenen}, None, ""
        yol, sil = None, False
        try:
            yol, sil = indir(kaynak["adres"])
            if kaynak.get("tur") == "sporekrani":
                kanallar, programlar, bilgi = sporekrani_oku(yol, istenen)
            else:
                kanallar, programlar = oku(yol, istenen)
        except Exception as e:  # kaynak acilmadiysa digerleriyle devam et
            hata = "%s: %s" % (type(e).__name__, e)
        finally:
            if sil and yol and os.path.exists(yol):
                os.remove(yol)
        durum = "ACILAMADI (" + hata + ")" if hata else "tamam" + (" (" + bilgi + ")" if bilgi else "")
        rapor.append("[%s] %s" % (kaynak["ad"], durum))

        for kimlik, ad in istenen.items():
            satirlar = programlar.get(kimlik) or []
            not_ = "yeni"
            if satirlar:
                yeni_satir += len(satirlar)
            else:
                sinir = simdi - dt.timedelta(days=ESKI_SATIR_GUN)
                satirlar = [p for p in eski.get(kimlik, [])
                            if (zaman(p.get("stop")) or zaman(p.get("start")) or simdi) >= sinir]
                not_ = "onceki dosyadan" if satirlar else "BOS"

            kaynak_kanal = kanallar.get(kimlik)
            kanal_ekle(tv, kimlik, [ad] + EK_ADLAR.get(kimlik, []), kaynak_kanal)

            # ayni kanal ve ayni baslangic iki kez gelirse biri atilir
            gorulen, tekil = set(), []
            for p in satirlar:
                anahtar = (p.get("start"), p.get("stop"), (p.findtext("title") or ""))
                if anahtar in gorulen:
                    continue
                gorulen.add(anahtar)
                tekil.append(p)
            en_uzak = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
            tekil.sort(key=lambda p: zaman(p.get("start")) or en_uzak)
            tum_programlar.extend(tekil)

            if tekil:
                ilk, son = tekil[0].get("start", ""), tekil[-1].get("start", "")
                rapor.append("  %-16s %-14s %4d satir (%s)  %s  ->  %s" % (kimlik, ad, len(tekil), not_, ilk, son))
            else:
                rapor.append("  %-16s %-14s    0 satir (BOS)" % (kimlik, ad))

            # ayni akisi numarali kanallara da yaz
            cogalt = COGALT.get(kimlik)
            if cogalt:
                ikon_kaynagi = None
                if kaynak_kanal is not None and kaynak_kanal.find("icon") is not None:
                    ikon_kaynagi = ET.Element("channel")
                    ikon_kaynagi.append(copy.deepcopy(kaynak_kanal.find("icon")))
                for n in range(cogalt["ilk"], cogalt["son"] + 1):
                    yeni_kimlik = cogalt["kimlik"].format(n=n)
                    kanal_ekle(tv, yeni_kimlik, [a.format(n=n) for a in cogalt["adlar"]], ikon_kaynagi)
                    tum_programlar.extend(kopyala(tekil, yeni_kimlik))
                    kopya_kanal += 1
                rapor.append("  + %s ... %s: ayni %d satir, %d kanala yazildi" % (
                    cogalt["kimlik"].format(n=cogalt["ilk"]), cogalt["kimlik"].format(n=cogalt["son"]),
                    len(tekil), cogalt["son"] - cogalt["ilk"] + 1))
        rapor.append("")

    if not tum_programlar:
        print("\n".join(rapor))
        print("Hicbir kanal icin satir yok; eski dosyaya dokunulmadi.", file=sys.stderr)
        return 1

    for p in tum_programlar:
        tv.append(p)
    temizle(tv)
    ET.indent(tv, space=" ")
    veri = ET.tostring(tv, encoding="utf-8", xml_declaration=True)
    with open(CIKTI, "wb") as f:
        f.write(veri)
    with gzip.GzipFile(CIKTI_GZ, "wb", mtime=0) as f:
        f.write(veri)

    rapor.append("Toplam: %d kanal (%d'i numarali kopya), %d satir (kaynaklardan %d yeni)" % (
        len(tv.findall("channel")), kopya_kanal, len(tum_programlar), yeni_satir))
    with open(DURUM, "w", encoding="utf-8") as f:
        f.write("\n".join(rapor) + "\n")
    print("\n".join(rapor))
    return 0


if __name__ == "__main__":
    sys.exit(main())
