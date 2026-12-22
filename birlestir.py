#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Uc ayri XMLTV kaynagindan yalniz secili 8 kanali alir ve tek dosyada birlestirir.
S Sport Plus akisini ayrica numarali S Sport Plus kanallarinin (1, 2, 3 ...) hepsine yazar.

Cikti: epg.xml, epg.xml.gz ve durum.txt (bu betigin yanina yazilir).
Yalniz Python 3 standart kutuphanesini kullanir.

Bir kaynak o gun acilmazsa ya da bir kanal icin bos gelirse, o kanalin
onceki ciktidaki satirlari korunur; boylece dosya bosalmaz.
"""
import copy
import datetime as dt
import gzip
import os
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
        "ad": "epgshare01 S Sport Plus",
        "adres": "https://epgshare01.online/epgshare01/epg_ripper_SSPORTPLUS1.xml.gz",
        "kanallar": {
            "S.Sport.Plus.tr": "S Sport Plus",
        },
    },
]

# Tek kanallik bir akisi, ayni adla baslayan numarali kanallara da yazar.
# Kaynakta S Sport Plus icin tek kanal var. Listedeki S Sport Plus 1, 2, 3 ...
# kanallarinin hepsi ayni akisi gostersin diye her numaraya ayri bir kanal kaydi acilir.
COGALT = {
    "S.Sport.Plus.tr": {
        "ilk": 1,
        "son": 20,  # listende 20'den buyuk numara varsa bu sayiyi buyut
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
YEREL_KLASOR = os.environ.get("EPG_YEREL_KLASOR", "")
ESKI_SATIR_GUN = 1  # onceki ciktidan tasinan satirlarda bundan eski olanlar atilir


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
        kanallar, programlar, hata = {}, {k: [] for k in istenen}, None
        yol, sil = None, False
        try:
            yol, sil = indir(kaynak["adres"])
            kanallar, programlar = oku(yol, istenen)
        except Exception as e:  # kaynak acilmadiysa digerleriyle devam et
            hata = "%s: %s" % (type(e).__name__, e)
        finally:
            if sil and yol and os.path.exists(yol):
                os.remove(yol)
        rapor.append("[%s] %s" % (kaynak["ad"], "ACILAMADI (" + hata + ")" if hata else "tamam"))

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
