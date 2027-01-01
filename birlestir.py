#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Uc XMLTV kaynagindan ve web sayfalarindan secili kanallari alir, tek dosyada birlestirir.
İdman TV yayinlari tv.mail.ru Baku sayfasindan Azerbaycan Turkcesi (Latin) basliklarla okunur,
gelecek gunlerin canli maclari LiveSoccerTV'den eklenir ve epgx.net yedekte tutulur.
CBC Sport icin epgx.net uzerindeki cbc-sport kimligi yedekte tutulurken LiveSoccerTV uzerindeki
canli mac fiksturu (Serie A, UEFA kupalari, Azerbaycan Premier Ligi) okunur.
S Sport Plus yayinlari sporekrani.com'daki kanal sayfasindan okunur ve ayrica numarali
S Sport Plus kanallarinin (1, 2, 3 ...) hepsine yazilir.
tabii Spor 1-7 maclari da sporekrani.com'dan okunur; sayfa her macin hangi numarali kanalda
oldugunu yazdigi icin her kanala yalniz kendi maclari yazilir.
open-epg Turkiye dosyasindaki diger butun kanallar da oldugu gibi eklenir; asagidaki listelerde
zaten bulunan kanallar bunun disinda tutulur ve onlarin kaynagi, kimligi, satirlari degismez.
open-epg bu kanallardan birinde ileriye dogru satir vermiyorsa (dosya aciliyor ama satirlar eskide
bitiyorsa) devami epgshare01 TR1 dosyasindaki ayni adli kanaldan eklenir (yedek_doldur).

Cikti: epg.xml, epg.xml.gz ve durum.txt (bu betigin yanina yazilir).
Yalniz Python 3 standart kutuphanesini kullanir.

Bir kaynak o gun acilmazsa ya da bir kanal icin bos gelirse, o kanalin
onceki ciktidaki satirlari korunur; boylece dosya bosalmaz.

Ara calisma (EPG_HAFIF=1): buyuk XMLTV dosyalari indirilmez, o kanallarin onceki ciktidaki
satirlari aynen tasinir; yalniz sporekrani.com sayfalari yeniden okunur. Mac numaralari sayfaya
gec girildigi icin (cogu zaman bir gun once ya da ayni sabah) bu sayfalar gunde birkac kez okunur.
"""
import copy
import datetime as dt
import gzip
import html
import http.client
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
        # Bu dosyadaki diger butun kanallar da eklenir (toplu_ekle). Dosya yine gunde bir kez iner.
        "toplu": True,
        "kanallar": {
            "SporSmart.tr": "Smart Spor",
            "SporSmart2.tr": "Smart Spor 2",
            "SSport.tr": "S Sport",
            "SSport2.tr": "S Sport 2",
            "TabiiSpor.tr": "tabii Spor",
            # Digiturk'un kendi rehberi 21:00 sonrasini vermiyor; bu kanalin aksami bu dosyada dolu.
            "beINMOVIESTURK.tr": "beIN MOVIES TURK",
            "MovieSmartTurk.tr": "MovieSmart Türk",
            "MovieSmartClassic.tr": "MovieSmart Classic",
            "DiziSmartMax.tr": "DiziSmart Max",
            # Bu yedi kanalin kaynagi Digiturk'un kendi rehberidir; o rehber 21:00-24:00 arasinda
            # baslayan yayinlari vermedigi icin bu kanallarda aksam saatleri bos kalir.
            # MAX 1 ve MAX 2'de mac olmadiginda kaynak yalniz kanal adini yazar.
            "beINMOVIESPREMIERE.tr": "beIN MOVIES PREMIERE",
            "beINMOVIESSTARS.tr": "beIN MOVIES STARS",
            "beINSPORTS5.tr": "beIN SPORTS 5",
            "beINSPORTSMAX1.tr": "beIN SPORTS MAX 1",
            "beINSPORTSMAX2.tr": "beIN SPORTS MAX 2",
            "beINSERIES1.tr": "beIN SERIES 1",
            "beINSERIES2.tr": "beIN SERIES 2",
        },
    },
    {
        # ayni dosyadan idman ve cbc-sport da yedek havuza alinir (ek indirme yapilmaz):
        # tv.mail.ru acilmazsa idman buradan dolar; epgx.net cbc-sport'u doldurmaya baslarsa otomatik alinir.
        "ad": "epgx.net",
        "adres": "https://epgx.net/epg.xml.gz",
        "yedek_oku": ("idman", "cbc-sport"),
        "kanallar": {
            "kazsport": "Qazsport",
        },
    },
    {
        # Bu dosyada ayni kanallarin buyuk harfli kimlikleri (beIN.SPORTS.1.tr ...) bostur;
        # aksam saatleri dahil dolu olanlar asagidaki kimliklerdir.
        "ad": "epgshare01 TR1",
        "adres": "https://epgshare01.online/epgshare01/epg_ripper_TR1.xml.gz",
        # Bu dosyanin butun kanallari ikinci kaynak olarak da okunur (yedek_doldur): open-epg'nin
        # "diger butun kanallar"indan biri ileriye dogru satir vermiyorsa devami buradan alinir.
        "yedek_havuz": True,
        "kanallar": {
            "Beinsports.tr": "beIN SPORTS 1",
            "Beinsports.2.tr": "beIN SPORTS 2",
            "Beinsports.3.tr": "beIN SPORTS 3",
            "Beinsports.4.tr": "beIN SPORTS 4",
            "Bein.Sports.Haber.tr": "beIN SPORTS HABER",
            "EUROSPORT.1.HD.tr": "Eurosport 1",
            "EUROSPORT.2.TR.HD.tr": "Eurosport 2",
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
    {
        # Web sayfasi: tabii'nin butun kanallarinin maclarini, her macin kanal adiyla verir.
        # sporekrani_kanalli_oku() her kanala yalniz kendi maclarini yazar. Gorunen ad,
        # sayfadaki kanal adiyla ayni olmalidir (buyuk-kucuk harf onemli degil).
        "ad": "sporekrani tabii Spor 1-7",
        "tur": "sporekrani_kanalli",
        "adres": "https://www.sporekrani.com/home/channel/tabii-spor",
        "kanallar": {
            "TabiiSpor1.tr": "tabii Spor 1",
            "TabiiSpor2.tr": "tabii Spor 2",
            "TabiiSpor3.tr": "tabii Spor 3",
            "TabiiSpor4.tr": "tabii Spor 4",
            "TabiiSpor5.tr": "tabii Spor 5",
            "TabiiSpor6.tr": "tabii Spor 6",
            "TabiiSpor7.tr": "tabii Spor 7",
        },
    },
    {
        # İdman TV: tv.mail.ru Baku sayfasi Azerbaycan Turkcesi (Latin) tam gunluk akisi verir;
        # ek_mac_adres ile gelecek gunlerin canli futbol maclari LiveSoccerTV'den eklenir,
        # sayfa acilmazsa epgx.net uzerindeki idman yedegi kullanilir.
        "ad": "tv.mail.ru İdman TV",
        "tur": "tvmail",
        "adres": "https://tv.mail.ru/baku/channel/3122/",
        "ek_mac_adres": "https://www.livesoccertv.com/tr/channels/idman-azerbaijan-tv/",
        "epgx_yedek": "idman",
        "kanallar": {
            "idman": "İdman TV",
        },
    },
    {
        # CBC Sport: Azerbaycan kablo operatorleri acik EPG vermedigi ve XMLTV kaynaklari su an bos
        # dondugu icin LiveSoccerTV canli mac fiksturu okunur; epgx.net cbc-sport yedekte tutulur
        # ve kaynak tekrar veri basmaya basladiginda bos saatleri otomatik doldurur.
        "ad": "LiveSoccerTV CBC Sport",
        "tur": "livesoccertv",
        "adres": "https://www.livesoccertv.com/tr/channels/cbc-sport-azerbaijan/",
        "epgx_yedek": "cbc-sport",
        "kanallar": {
            "cbc-sport": "CBC Sport",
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
    "idman": ["Idman TV", "İdman", "Idman", "İdman TV HD", "Idman TV HD", "AzTV Idman", "AzTV Idman HD", "AzTV Idman [AZ]", "İdman Azərbaycan", "AZ: İdman TV"],
    "cbc-sport": ["CBC Sport HD", "CBC SPORT", "CBC SPORT HD", "CBC Sport AZ", "CBC Sport Azerbaijan", "AZ: CBC Sport", "AZ: CBC Sport HD"],
    "kazsport": ["QazSport", "Kazsport", "Qazsport TV"],
    "S.Sport.Plus.tr": ["S Sport+", "SSport Plus"],
}
for _n in range(1, 8):
    EK_ADLAR["TabiiSpor%d.tr" % _n] = ["Tabii Spor %d" % _n, "tabii Spor %d HD" % _n, "TABII SPOR %d" % _n]
for _kimlik, _n in (("Beinsports.tr", 1), ("Beinsports.2.tr", 2), ("Beinsports.3.tr", 3), ("Beinsports.4.tr", 4)):
    EK_ADLAR[_kimlik] = ["beIN SPORTS %d HD" % _n, "beIN Sports %d" % _n, "Bein Sports %d" % _n,
                         "beIN SPORTS %d FHD" % _n, "TR: beIN SPORTS %d" % _n]
EK_ADLAR["Bein.Sports.Haber.tr"] = ["beIN SPORTS Haber", "beIN SPORTS HABER HD", "Bein Sports Haber",
                                    "TR: beIN SPORTS HABER"]
EK_ADLAR["EUROSPORT.1.HD.tr"] = ["EUROSPORT 1", "Eurosport 1 HD", "Eurosport", "TR: Eurosport 1"]
EK_ADLAR["EUROSPORT.2.TR.HD.tr"] = ["EUROSPORT 2", "Eurosport 2 HD", "TR: Eurosport 2"]
EK_ADLAR["beINMOVIESTURK.tr"] = ["beIN MOVIES Türk", "beIN MOVIES TURK HD", "beIN Movies Turk",
                                 "Bein Movies Turk", "TR: beIN MOVIES TURK"]
EK_ADLAR["MovieSmartTurk.tr"] = ["MovieSmart Turk", "Movie Smart Türk", "Moviesmart Türk", "MOVIESMART TÜRK",
                                 "MovieSmart Türk HD", "TR: MovieSmart Türk"]
EK_ADLAR["MovieSmartClassic.tr"] = ["Movie Smart Classic", "Moviesmart Classic", "MOVIESMART CLASSIC",
                                    "MovieSmart Classic HD", "TR: MovieSmart Classic"]
EK_ADLAR["DiziSmartMax.tr"] = ["Dizi Smart Max", "Dizismart Max", "DIZISMART MAX", "DiziSmart Max HD",
                               "TR: DiziSmart Max"]
EK_ADLAR["beINMOVIESPREMIERE.tr"] = ["beIN MOVIES Premiere", "beIN MOVIES PREMIERE HD", "beIN Movies Premiere",
                                     "Bein Movies Premiere", "TR: beIN MOVIES PREMIERE"]
EK_ADLAR["beINMOVIESSTARS.tr"] = ["beIN MOVIES Stars", "beIN MOVIES STARS HD", "beIN Movies Stars",
                                  "Bein Movies Stars", "TR: beIN MOVIES STARS"]
EK_ADLAR["beINSPORTS5.tr"] = ["beIN SPORTS 5 HD", "beIN Sports 5", "Bein Sports 5", "beIN SPORTS 5 FHD",
                              "TR: beIN SPORTS 5"]
for _n in (1, 2):
    EK_ADLAR["beINSPORTSMAX%d.tr" % _n] = ["beIN SPORTS MAX %d HD" % _n, "beIN Sports Max %d" % _n,
                                           "Bein Sports Max %d" % _n, "beIN SPORTS MAX %d FHD" % _n,
                                           "TR: beIN SPORTS MAX %d" % _n]
    EK_ADLAR["beINSERIES%d.tr" % _n] = ["beIN SERIES %d HD" % _n, "beIN Series %d" % _n, "Bein Series %d" % _n,
                                        "beIN SERIES %d FHD" % _n, "TR: beIN SERIES %d" % _n]

# Ayni kanal, listelerde baska bir kimlikle (tvg-id) de gecebilir. Buradaki her kimlik icin
# ayni satirlarla ikinci bir kanal kaydi acilir; boylece hangi kimlik kullanilirsa kullanilsin eslesir.
ES_KIMLIK = {
    "Beinsports.tr": ["beIN.SPORTS.1.tr"],
    "Beinsports.2.tr": ["beIN.SPORTS.2.tr"],
    "Beinsports.3.tr": ["beIN.SPORTS.3.tr"],
    "Beinsports.4.tr": ["beIN.SPORTS.4.tr"],
    "Bein.Sports.Haber.tr": ["beIN.SPORTS.HABER.tr", "beIN.SPORTS.HABER.HD.tr"],
    "EUROSPORT.1.HD.tr": ["EUROSPORT.1.tr"],
    "EUROSPORT.2.TR.HD.tr": ["EUROSPORT.2.tr"],
    "beINMOVIESTURK.tr": ["beIN.MOVIES.TURK.tr"],
    "beINMOVIESPREMIERE.tr": ["beIN.MOVIES.PREMIERE.tr"],
    "beINMOVIESSTARS.tr": ["beIN.MOVIES.STARS.tr"],
    "beINSPORTS5.tr": ["beIN.SPORTS.5.tr"],
    "beINSPORTSMAX1.tr": ["beIN.SPORTS.MAX.1.tr"],
    "beINSPORTSMAX2.tr": ["beIN.SPORTS.MAX.2.tr"],
    "beINSERIES1.tr": ["beIN.SERIES.1.tr"],
    "beINSERIES2.tr": ["beIN.SERIES.2.tr"],
    "idman": ["Idman.az", "IdmanTV.az", "idman-tv"],
    "cbc-sport": ["CBCSport.az", "CBC.Sport.az", "cbcsport"],
}

# open-epg Turkiye dosyasindan "diger butun kanallar" alinirken disarida tutulacaklar.
# Listelerde zaten bulunan kanallar kendiliginden disarida kalir: kimligi ayni olanlar ve adi
# (buyuk-kucuk harf, bosluk, nokta, sondaki .tr ve HD eki sayilmadan) ayni olanlar.
# Bunlarin disinda bir kanali disarida tutmak icin buraya "open-epg kimligi": "neden" yazilir.
TOPLU_HARIC = {
}

# open-epg, Digiturk'un rehberinden gelen bazi kanallari uc saat erken yaziyor (Aralik 2026'da
# beIN MOVIES STARS ve beIN SERIES 1-2 boyle: Digiturk'te 20:00'de baslayan yayin dosyada 17:00'de gorunuyor).
# Digiturk'un rehberi 21:00-24:00 arasinda baslayan satir vermedigi icin, saatleri dogru yazilmis
# bir kanalda o saatlerde baslayan satir olmaz, 18:00-21:00 arasinda ise olur. Bir kanalda tersi
# gorulurse (18:00-21:00 arasinda hic satir yok, 21:00-24:00 arasinda var) satirlar uc saat ileri
# alinir. Kaynak duzelirse kosul saglanmaz ve saatlere dokunulmaz. Yalniz bu kanallara bakilir.
KAYMA_DENETIMI = ("beINMOVIESPREMIERE.tr", "beINMOVIESSTARS.tr", "beINSPORTS5.tr",
                  "beINSERIES1.tr", "beINSERIES2.tr",
                  # "Diger butun kanallar" arasindaki Digiturk kanallari: 25 Aralik 2026'da bu yedisinde
                  # ayni iz goruldu (gunun ilk satiri 21:00'de basliyor, 18:00-21:00 arasi bos).
                  "beIN.tr", "beINHAndE.tr", "CBeebies.tr", "RAI1.tr", "MEZZO.tr",
                  "ALJAZEERACHANNEL.tr", "MCMTOP.tr")
KAYMA = dt.timedelta(hours=3)

# Ikinci kaynak: open-epg'nin dosyasi aciliyor ama bir kanalin satirlari ileriye ulasmiyor olabilir.
# 1 Ocak 2027'de boyle oldu: TRT 1, atv, Kanal D, TRT Spor ve 40 kadar kanalin satirlari 31 Aralik
# gece yarisinda bitiyordu, kaynak "tamam" gorundugu icin de fark edilmedi. Tam calismada, "diger butun
# kanallar"dan birinin son satiri su andan YEDEK_UFUK kadar ileriye ulasmiyorsa devami, "yedek_havuz"
# isaretli kaynaktaki ayni adli kanaldan eklenir (ad karsilastirmasi anahtar() ile). open-epg duzelince
# kosul saglanmaz ve ikinci kaynaga bakilmaz. Tam calisma gunde bir kez oldugu icin ufuk bir gundur.
YEDEK_UFUK = dt.timedelta(hours=24)
# Adi ikinci kaynakta baska yazilan kanallar: open-epg kimligi -> ikinci kaynaktaki kimlik.
YEDEK_ESLEME = {
    "24.tr": "24.TV.tr",
    "NHKWORLDJAPAN.tr": "NHK.WORLD.tr",
}

KLASOR = os.path.dirname(os.path.abspath(__file__))
CIKTI = os.path.join(KLASOR, "epg.xml")
CIKTI_GZ = CIKTI + ".gz"
DURUM = os.path.join(KLASOR, "durum.txt")

# Deneme icin: bu degisken bir klasor gosterirse dosyalar internetten degil oradan okunur.
# Dosya adi adresin son parcasidir (sporekrani sayfasi icin: s-sport-plus).
YEREL_KLASOR = os.environ.get("EPG_YEREL_KLASOR", "")
ESKI_SATIR_GUN = 1  # onceki ciktidan tasinan satirlarda bundan eski olanlar atilir
# Bu dosyayi okuyan TV uygulamasi acilmis halini 12 MiB'ta keser ve o noktada dosyanin tamamini
# reddeder; o zaman listelerdeki kanallarin rehberi de yenilenmez. Acilmis dosya asagidaki siniri gecerse
# yalniz "diger butun kanallar"in satirlari azaltilir: once bitmis yayinlar (en eskisinden baslayarak),
# sonra en ileri tarihli satirlar. Listelerdeki kanallarin satirlarina ve kanal kayitlarina dokunulmaz.
# Deneme icin EPG_BOYUT_SINIRI ile baska bir sinir (bayt) verilebilir.
BOYUT_SINIRI = int(os.environ.get("EPG_BOYUT_SINIRI", "") or 11 * 1024 * 1024)
# Ara calisma: XMLTV dosyalari indirilmez, yalniz web sayfalari yeniden okunur.
HAFIF = os.environ.get("EPG_HAFIF", "") not in ("", "0")
# Deneme icin: "simdi" yerine kullanilacak an, ornek 2026-12-09T18:30:00+00:00
SIMDI = os.environ.get("EPG_SIMDI", "")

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
        yol = os.path.join(YEREL_KLASOR, os.path.basename(adres.rstrip("/")))
        if not os.path.exists(yol):
            raise FileNotFoundError(yol)
        return yol, False
    ua = os.environ.get("EPG_USER_AGENT", "").strip() or (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        if ("tv.mail.ru" in adres or "livesoccertv.com" in adres)
        else "Mozilla/5.0 (compatible; epg-birlestir/1.0)"
    )
    istek = urllib.request.Request(
        adres,
        headers={"User-Agent": ua, "Accept-Language": "tr-TR,tr;q=0.9,az;q=0.8,en;q=0.7"},
    )
    gecici = tempfile.NamedTemporaryFile(delete=False, suffix=".indirilen")
    with urllib.request.urlopen(istek, timeout=180) as yanit, gecici:
        try:
            shutil.copyfileobj(yanit, gecici)
        except http.client.IncompleteRead as e:
            if adres.endswith(".gz"):
                raise
            gecici.write(e.partial)
    return gecici.name, True


def ac(yol):
    """Dosya gzip ise acarak, degilse dogrudan okur."""
    with open(yol, "rb") as f:
        bas = f.read(2)
    if bas == b"\x1f\x8b":
        return gzip.open(yol, "rb")
    return open(yol, "rb")


def oku(yol, istenen, hepsi=False, ek_kimlikler=()):
    """XMLTV dosyasini akis halinde okur; yalniz istenen kanallari tutar (hepsi=True ise tumunu)."""
    hedef = set(istenen) | set(ek_kimlikler)
    kanallar = {}
    programlar = {k: [] for k in hedef}
    with ac(yol) as akis:
        kok = None
        for olay, eleman in ET.iterparse(akis, events=("start", "end")):
            if olay == "start":
                if kok is None:
                    kok = eleman
                continue
            if eleman.tag == "channel":
                kimlik = eleman.get("id")
                if kimlik in hedef or (hepsi and kimlik):
                    kanallar[kimlik] = copy.deepcopy(eleman)
                kok.clear()
            elif eleman.tag == "programme":
                kimlik = eleman.get("channel")
                if kimlik in hedef:
                    programlar[kimlik].append(copy.deepcopy(eleman))
                elif hepsi and kimlik:
                    programlar.setdefault(kimlik, []).append(copy.deepcopy(eleman))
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


def sporekrani_durumu(metin):
    """Sayfaya gomulu veri blogunun (window.__INITIAL_STATE__) "common" bolumunu verir; yoksa None."""
    isaret = "window.__INITIAL_STATE__"
    yer = metin.find(isaret)
    if yer < 0:
        return None
    yer = metin.find("{", yer + len(isaret))
    if yer < 0:
        return None
    try:
        veri, _ = json.JSONDecoder().raw_decode(metin, yer)
        ortak = veri["common"]
    except (ValueError, KeyError, TypeError):
        return None
    return ortak if isinstance(ortak, dict) else None


def kanal_adlari(satir, rehber):
    """Bir yayinin kanal adlari. Sayfa kanallari numarayla verir, adlar ayri bir rehberdedir."""
    adlar = []
    kanallar = satir.get("channels")
    for k in kanallar if isinstance(kanallar, list) else []:
        if isinstance(k, dict):
            ad = k.get("name")
        else:
            kayit = rehber.get(str(k)) if isinstance(rehber, dict) else None
            ad = kayit.get("name") if isinstance(kayit, dict) else None
        if duz(ad):
            adlar.append(duz(ad))
    return adlar


def sporekrani_veriden(metin):
    """Yayinlari sayfaya gomulu veri blogundan (window.__INITIAL_STATE__) okur."""
    ortak = sporekrani_durumu(metin)
    if ortak is None:
        return []
    satirlar, rehber = ortak.get("eventRows"), ortak.get("eventChannels")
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
        yayin = yayin_kur(len(yayinlar), baslangic.replace(tzinfo=TR_SAATI),
                          ad, ev, dep, lig, duz(s.get("sport_name")), mac)
        yayin["kanallar"] = kanal_adlari(s, rehber)
        yayinlar.append(yayin)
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


def sporekrani_kanalli_oku(yol, istenen):
    """sporekrani.com sayfasindaki yayinlari, sayfada yazan kanal adina gore kanallara dagitir.

    tabii Spor 1-7 yalniz mac saatinde acilan kanallardir. Sayfa her macin hangi numarada
    oldugunu yazar; her kanala yalniz kendi maclari yazilir. Numarasi yazilmamis maclar
    (sayfada yalniz "tabii Spor" diye gecenler) hicbir numarali kanala yazilmaz.
    Sayfada o an hic mac olmamasi hata degildir: mac olmayan gunlerde bu kanallar bostur.
    Sayfa yalniz baslangic saatini verir; bitis, spora gore tahmini suredir.
    """
    with ac(yol) as akis:
        metin = akis.read().decode("utf-8", "replace")
    ortak = sporekrani_durumu(metin)
    if ortak is None or not isinstance(ortak.get("eventRows"), list):
        raise ValueError("sayfada veri blogu bulunamadi")
    yayinlar = sporekrani_veriden(metin)

    programlar, yazilan = {}, 0
    for kimlik, ad in istenen.items():
        kendi = [y for y in yayinlar if sade(ad) in [sade(k) for k in y["kanallar"]]]
        kendi.sort(key=lambda y: (y["baslangic"], y["sira"]))
        programlar[kimlik] = []
        i = 0
        while i < len(kendi):
            j = i + 1
            while j < len(kendi) and kendi[j]["baslangic"] == kendi[i]["baslangic"]:
                j += 1
            grup = kendi[i:j]
            ana = next((y for y in grup if y["mac"]), grup[0])
            bitis = ana["baslangic"] + dt.timedelta(minutes=max(y["sure"] for y in grup))
            if j < len(kendi):
                bitis = min(bitis, kendi[j]["baslangic"])
            parcalar = [ana["etiket"] + "."] if ana["etiket"] else []
            yaninda = []
            for y in grup:
                if y is not ana and sade(y["baslik"]) != sade(ana["baslik"]) and etiketli(y) not in yaninda:
                    yaninda.append(etiketli(y))
            if yaninda:
                parcalar.append("Aynı saatte: " + "; ".join(yaninda) + ".")
            p = ET.Element("programme", {"start": xmltv_zamani(ana["baslangic"]),
                                         "stop": xmltv_zamani(bitis), "channel": kimlik})
            ET.SubElement(p, "title", {"lang": "tr"}).text = ana["baslik"]
            if parcalar:
                ET.SubElement(p, "desc", {"lang": "tr"}).text = " ".join(parcalar)
            ET.SubElement(p, "category", {"lang": "tr"}).text = "Sport"
            programlar[kimlik].append(p)
            i = j
        yazilan += len(programlar[kimlik])
    bilgi = "sayfada %d yayin, bu kanallara %d satir" % (len(yayinlar), yazilan)
    return {}, programlar, bilgi


# --- tv.mail.ru (Baku) ve LiveSoccerTV okuyuculari ---
ULKE_BAYRAK = {
    "azerbaijan": "Azerbaycan",
    "england": "İngiltere",
    "italy": "İtalya",
    "germany": "Almanya",
    "spain": "İspanya",
    "france": "Fransa",
    "turkey": "Türkiye",
    "portugal": "Portekiz",
    "netherlands": "Hollanda",
}

LSTV_SATIR_RE = re.compile(r'<tr\b[^>]*class=["\'][^"\']*\bmatchrow\b[^"\']*["\'][^>]*>(.*?)</tr>', re.S)
LSTV_DV_RE = re.compile(r"\bdv=['\"](\d{10,13})['\"]")
LSTV_MAC_RE = re.compile(r'<td[^>]*class=["\'][^"\']*\bmatchcol\b[^"\']*["\'][^>]*>.*?<a\b[^>]*>(.*?)</a>', re.S)
LSTV_LIG_RE = re.compile(
    r'<td[^>]*class=["\'][^"\']*\bcompcell_right\b[^"\']*["\'][^>]*>.*?'
    r'(?:<a\b([^>]*)>(.*?)</a>|<span\b([^>]*)>(.*?)</span>)',
    re.S,
)
LD_JSON_RE = re.compile(r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S)


def tvmail_baslik_temizle(ad):
    """tv.mail.ru Azerbaycan Turkcesi basliklarindaki Rusca canli yayin ekini Turkcelestirir."""
    ad = duz(ad)
    canli = False
    for ek in (". Прямая трансляция", "Прямая трансляция"):
        if ek in ad:
            ad = ad.replace(ek, "").strip(" .,-")
            canli = True
    ad = re.sub(r"\.([A-ZÇƏĞİÖŞÜ])", r". \1", ad)
    if canli and "(Canlı)" not in ad:
        ad = ad + " (Canlı)"
    return ad, canli


def tvmail_oku(yol, istenen):
    """tv.mail.ru/baku kanal sayfasindan Azerbaycan Turkcesi (Latin) tam gunluk yayin akisini okur."""
    with ac(yol) as akis:
        metin = akis.read().decode("utf-8", "replace")

    kayitlar = []
    nereden = ""
    isaret = "kinotv-preload-script"
    yer = metin.find(isaret)
    if yer >= 0:
        basi = metin.find("{", yer)
        sonu = metin.find("</script>", yer)
        if 0 <= basi < sonu:
            try:
                veri, _ = json.JSONDecoder().raw_decode(metin[basi:sonu], 0)
                olaylar = ((veri.get("page_data") or {}).get("events")) or []
                for o in olaylar:
                    if not isinstance(o, dict):
                        continue
                    b_ts, s_ts = o.get("start_ts"), o.get("stop_ts")
                    ad, canli = tvmail_baslik_temizle(o.get("name") or "")
                    if not (isinstance(b_ts, (int, float)) and isinstance(s_ts, (int, float)) and s_ts > b_ts and ad):
                        continue
                    bas = dt.datetime.fromtimestamp(b_ts, tz=dt.timezone.utc).astimezone(TR_SAATI)
                    bit = dt.datetime.fromtimestamp(s_ts, tz=dt.timezone.utc).astimezone(TR_SAATI)
                    kayitlar.append((bas, bit, ad, "Canlı yayın." if canli else ""))
                if kayitlar:
                    nereden = "sayfa verisinden"
            except (ValueError, TypeError):
                kayitlar = []

    if not kayitlar:
        for blok in LD_JSON_RE.findall(metin):
            try:
                dizi = json.loads(blok.strip())
            except ValueError:
                continue
            if not isinstance(dizi, list):
                continue
            for o in dizi:
                if not isinstance(o, dict) or o.get("@type") != "Event":
                    continue
                try:
                    bas = dt.datetime.fromisoformat(str(o.get("startDate")).replace("Z", "+00:00")).astimezone(TR_SAATI)
                    bit = dt.datetime.fromisoformat(str(o.get("endDate")).replace("Z", "+00:00")).astimezone(TR_SAATI)
                except ValueError:
                    continue
                ad, canli = tvmail_baslik_temizle(o.get("name") or "")
                if ad and bit > bas:
                    kayitlar.append((bas, bit, ad, "Canlı yayın." if canli else ""))
            if kayitlar:
                nereden = "schema.org verisinden"
                break

    if not kayitlar:
        raise ValueError("tv.mail.ru sayfasinda yayin bulunamadi")

    kayitlar.sort(key=lambda x: x[0])
    programlar = {}
    for kimlik in istenen:
        programlar[kimlik] = []
        for bas, bit, ad, aciklama in kayitlar:
            p = ET.Element("programme", {"start": xmltv_zamani(bas), "stop": xmltv_zamani(bit), "channel": kimlik})
            ET.SubElement(p, "title", {"lang": "az"}).text = ad
            if aciklama:
                ET.SubElement(p, "desc", {"lang": "tr"}).text = aciklama
            ET.SubElement(p, "category", {"lang": "tr"}).text = "Sport"
            programlar[kimlik].append(p)
    bilgi = "%d satir, %s" % (len(kayitlar), nereden)
    return {}, programlar, bilgi


def livesoccertv_maclari_ayikla(metin):
    """LiveSoccerTV kanal sayfasindan (baslangic_tr, baslik, etiket, canli) listesi dondurur."""
    maclar = []
    nereden = ""
    for satir_html in LSTV_SATIR_RE.findall(metin):
        dv_m = LSTV_DV_RE.search(satir_html)
        mac_m = LSTV_MAC_RE.search(satir_html)
        if not (dv_m and mac_m):
            continue
        ham_ts = int(dv_m.group(1))
        if ham_ts > 10**11:
            ham_ts = ham_ts // 1000
        bas = dt.datetime.fromtimestamp(ham_ts, tz=dt.timezone.utc).astimezone(TR_SAATI)
        ad = duz(re.sub(r"<[^>]+>", "", mac_m.group(1))).replace(" vs ", " – ").replace(" - ", " – ")
        if not ad:
            continue
        canli = "livecell live" in satir_html
        etiket = ""
        lig_m = LSTV_LIG_RE.search(satir_html)
        if lig_m:
            ozellik = lig_m.group(1) or lig_m.group(3) or ""
            lig_adi = duz(re.sub(r"<[^>]+>", "", lig_m.group(2) or lig_m.group(4) or ""))
            bayrak_m = re.search(r'class=["\'][^"\']*\bflag\s+([a-z0-9_-]+)', ozellik)
            ulke = ULKE_BAYRAK.get(bayrak_m.group(1), "") if bayrak_m else ""
            if ulke and lig_adi and sade(ulke) not in sade(lig_adi) and "uefa" not in sade(lig_adi):
                etiket = ulke + " " + lig_adi
            else:
                etiket = lig_adi
        maclar.append((bas, ad, etiket, canli))
    if maclar:
        nereden = "tablo satirlarindan"
        return maclar, nereden

    # Tablo yapisi degisirse gomulu Schema.org BroadcastEvent yedegi
    for blok in LD_JSON_RE.findall(metin):
        try:
            veri = json.loads(blok.strip())
        except ValueError:
            continue
        graf = veri.get("@graph") if isinstance(veri, dict) else None
        for dugum in graf if isinstance(graf, list) else []:
            if not isinstance(dugum, dict) or dugum.get("@type") != "ItemList":
                continue
            for oge in dugum.get("itemListElement") or []:
                yayin = oge.get("item") if isinstance(oge, dict) else None
                if not isinstance(yayin, dict) or yayin.get("@type") != "BroadcastEvent":
                    continue
                try:
                    bas = dt.datetime.fromisoformat(str(yayin.get("startDate")).replace("Z", "+00:00")).astimezone(TR_SAATI)
                except ValueError:
                    continue
                ad = duz(yayin.get("name") or "").split(",")[0].replace(" vs ", " – ")
                if ad:
                    maclar.append((bas, ad, "", bool(yayin.get("isLiveBroadcast"))))
    if maclar:
        nereden = "schema.org verisinden"
    return maclar, nereden


def livesoccertv_oku(yol, istenen):
    """LiveSoccerTV kanal sayfasindaki yaklasan maclari XMLTV rehber satirlarina cevirir.

    Futbol kislik ara donemlerinde veya mac olmayan haftalarda sayfa 0 mac donebilir;
    tabii Spor 1-7 gibi bu da olagandir, hata sayilmaz.
    """
    with ac(yol) as akis:
        metin = akis.read().decode("utf-8", "replace")
    if "Live Soccer TV" not in metin and "livesoccertv" not in metin.lower():
        raise ValueError("LiveSoccerTV sayfasi dogrulanamadi")

    maclar, nereden = livesoccertv_maclari_ayikla(metin)
    maclar.sort(key=lambda x: x[0])

    satirlar = []
    i = 0
    while i < len(maclar):
        j = i + 1
        while j < len(maclar) and maclar[j][0] == maclar[i][0]:
            j += 1
        grup = maclar[i:j]
        bas, ad, etiket, canli = grup[0]
        if canli and "(Canlı)" not in ad:
            gorunen_ad = ad + " (Canlı)"
        else:
            gorunen_ad = ad
        bit = bas + dt.timedelta(minutes=SPOR_SURE["futbol"][0])
        if j < len(maclar):
            bit = min(bit, maclar[j][0])
        parcalar = []
        if etiket:
            parcalar.append(etiket + (" (Canlı Yayın)." if canli else "."))
        elif canli:
            parcalar.append("Canlı Yayın.")
        yaninda = [g[1] + (" (" + g[2] + ")" if g[2] else "") for g in grup[1:] if sade(g[1]) != sade(ad)]
        if yaninda:
            parcalar.append("Aynı saatte: " + "; ".join(yaninda) + ".")
        if bit > bas:
            satirlar.append((bas, bit, gorunen_ad, " ".join(parcalar)))
        i = j

    programlar = {}
    for kimlik in istenen:
        programlar[kimlik] = []
        for bas, bit, baslik, aciklama in satirlar:
            p = ET.Element("programme", {"start": xmltv_zamani(bas), "stop": xmltv_zamani(bit), "channel": kimlik})
            ET.SubElement(p, "title", {"lang": "tr"}).text = baslik
            if aciklama:
                ET.SubElement(p, "desc", {"lang": "tr"}).text = aciklama
            ET.SubElement(p, "category", {"lang": "tr"}).text = "Sport"
            programlar[kimlik].append(p)
    bilgi = "%d mac%s" % (len(satirlar), (", " + nereden) if nereden else "")
    return {}, programlar, bilgi


def katman_birlestir(ust_satirlar, alt_satirlar, kimlik):
    """Ust katmandaki yayinlarla cakismayan bos saat araliklarini alt katmandan tamamlar."""
    birlesik = list(ust_satirlar)
    araliklar = [(zaman(p.get("start")), zaman(p.get("stop"))) for p in birlesik]
    eklenen = 0
    for ham in alt_satirlar:
        bas, bit = zaman(ham.get("start")), zaman(ham.get("stop"))
        if bas is None or bit is None or bit <= bas:
            continue
        if any(mb is not None and ms is not None and (min(bit, ms) - max(bas, mb)).total_seconds() >= 600
               for mb, ms in araliklar):
            continue
        k = copy.deepcopy(ham)
        k.set("channel", kimlik)
        birlesik.append(k)
        araliklar.append((bas, bit))
        eklenen += 1
    return birlesik, eklenen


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


def kaydir(metin, fark):
    """XMLTV zamanini fark kadar ileri alir; saat dilimi eki oldugu gibi kalir."""
    if not metin:
        return metin
    parca = metin.strip().split()
    try:
        t = dt.datetime.strptime(parca[0][:14], "%Y%m%d%H%M%S") + fark
    except ValueError:
        return metin
    return " ".join([t.strftime("%Y%m%d%H%M%S")] + parca[1:])


def uc_saat_erken_mi(satirlar):
    """Kanalin satirlari uc saat erken mi yazilmis? Aciklamasi KAYMA_DENETIMI'nin ustunde."""
    aksam_oncesi, gece = 0, 0
    for p in satirlar:
        t = zaman(p.get("start"))
        if t is None:
            continue
        saat = t.astimezone(TR_SAATI).hour
        if 18 <= saat < 21:
            aksam_oncesi += 1
        elif saat >= 21:
            gece += 1
    return aksam_oncesi == 0 and gece >= 2


def onceki_cikti():
    """Varsa onceki epg.xml dosyasindaki satirlari ve kanal kayitlarini kanal kanal dondurur."""
    programlar, kanallar = {}, {}
    if not os.path.exists(CIKTI):
        return programlar, kanallar
    try:
        kok = ET.parse(CIKTI).getroot()
    except ET.ParseError:
        return programlar, kanallar
    for p in kok.findall("programme"):
        programlar.setdefault(p.get("channel"), []).append(p)
    for k in kok.findall("channel"):
        kanallar[k.get("id")] = k
    return programlar, kanallar


def simdiki_an():
    """Su an (UTC). Denemede EPG_SIMDI ile baska bir an verilebilir."""
    if SIMDI:
        an = dt.datetime.fromisoformat(SIMDI.replace("Z", "+00:00"))
        if an.tzinfo is None:
            an = an.replace(tzinfo=dt.timezone.utc)
        return an.astimezone(dt.timezone.utc)
    return dt.datetime.now(dt.timezone.utc)


def baslamis_olanlar(eskiler, yeniler, simdi, sinir):
    """Onceki dosyadan, baslamis olup yeni listede yer almayan satirlari verir.

    Sayfa, baslamis bir maci listesinden dusurebilir. O sirada yayinda olan macin rehberden
    silinmemesi icin onceki dosyadaki baslamis satirlar tasinir; yeni bir satirla ayni
    saate denk gelen eski satir tasinmaz.
    """
    araliklar = [(zaman(p.get("start")), zaman(p.get("stop"))) for p in yeniler]
    tasinan = []
    for p in eskiler:
        bas, bit = zaman(p.get("start")), zaman(p.get("stop"))
        if bas is None or bas >= simdi or (bit or bas) < sinir:
            continue
        bit = bit or bas
        if any(yb is not None and yb < bit and (ys or yb) > bas or yb == bas for yb, ys in araliklar):
            continue
        tasinan.append(p)
    return tasinan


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


SON_EKLER = ("tr", "hd", "fhd", "uhd", "sd")


def anahtar(metin):
    """Iki adin ayni kanal olup olmadigini anlamak icin sade anahtar.

    Buyuk-kucuk harf, bosluk, nokta, bastaki "TR:" ve sondaki .tr / HD ekleri sayilmaz:
    "beIN SPORTS 1.tr", "TR: beIN SPORTS 1 HD" ve "Bein Sports 1" ayni anahtari verir.
    """
    parcalar = re.findall(r"[a-z0-9]+", sade(metin))
    if len(parcalar) > 1 and parcalar[0] == "tr":
        parcalar = parcalar[1:]
    while len(parcalar) > 1 and parcalar[-1] in SON_EKLER:
        parcalar.pop()
    return "".join(parcalar)


def sabit_kimlikler():
    """Yukaridaki listelerden cikan butun kanal kimlikleri (es kimlikler ve numarali kopyalar dahil)."""
    kimlikler = set()
    for kaynak in KAYNAKLAR:
        for kimlik in kaynak["kanallar"]:
            kimlikler.add(kimlik)
            kimlikler.update(ES_KIMLIK.get(kimlik, []))
            cogalt = COGALT.get(kimlik)
            if cogalt:
                kimlikler.update(cogalt["kimlik"].format(n=n)
                                 for n in range(cogalt["ilk"], cogalt["son"] + 1))
    return kimlikler


def mevcut_anahtarlar():
    """Listelerde zaten bulunan kanallarin adlarindan cikan anahtarlar."""
    anahtarlar = set()
    for kaynak in KAYNAKLAR:
        for kimlik, ad in kaynak["kanallar"].items():
            for metin in [ad] + EK_ADLAR.get(kimlik, []) + ES_KIMLIK.get(kimlik, []):
                anahtarlar.add(anahtar(metin))
            cogalt = COGALT.get(kimlik)
            if cogalt:
                for n in range(cogalt["ilk"], cogalt["son"] + 1):
                    for metin in [cogalt["kimlik"]] + cogalt["adlar"]:
                        anahtarlar.add(anahtar(metin.format(n=n)))
    anahtarlar.discard("")
    return anahtarlar


def temiz_ad(ad):
    """open-epg kanal adlarinin sonundaki .tr ekini atar: "TRT 1.tr" -> "TRT 1"."""
    ad = (ad or "").strip()
    return ad[:-3].strip() if ad.lower().endswith(".tr") and len(ad) > 3 else ad


def toplu_ekle(kanallar, programlar, istenen, okundu, hafif, eski, eski_kanallar, simdi, rapor):
    """Kaynaktaki diger butun kanallari hazirlar: (kanal kayitlari, satirlar, yeni satir sayisi).

    Listelerde zaten bulunan kanallar atlanir. Kaynak okunamadiysa ya da ara calismaysa, onceki
    dosyadaki ayni kanallar tasinir. Ara calismada satirlar hic degistirilmeden tasinir; boylece
    dosyanin bu bolumu ayni kalir ve depo gereksiz buyumez.
    """
    sabit, mevcut = sabit_kimlikler(), mevcut_anahtarlar()
    sinir = simdi - dt.timedelta(days=ESKI_SATIR_GUN)

    def tasinan(kimlik, suz):
        eskiler = eski.get(kimlik, [])
        if not suz:
            return list(eskiler)
        return [p for p in eskiler
                if (zaman(p.get("stop")) or zaman(p.get("start")) or simdi) >= sinir]

    adaylar, haric = [], []  # aday: (kimlik, kanal kaydi, satirlar, not, kaynaktan mi)
    if okundu:
        for kimlik, kayit in kanallar.items():
            if kimlik in istenen:
                continue
            adlar = [(dn.text or "").strip() for dn in kayit.findall("display-name")]
            neden = TOPLU_HARIC.get(kimlik)
            if not neden and kimlik in sabit:
                neden = "ayni kimlik"
            if not neden and any(anahtar(m) in mevcut for m in [kimlik] + adlar):
                neden = "ayni ad"
            if neden:
                haric.append("%s (%s)" % (kimlik, temiz_ad(adlar[0]) if adlar and adlar[0] else neden))
                continue
            satirlar, not_ = programlar.get(kimlik) or [], "yeni"
            if kimlik in KAYMA_DENETIMI and uc_saat_erken_mi(satirlar):
                for p in satirlar:
                    p.set("start", kaydir(p.get("start"), KAYMA))
                    if p.get("stop"):
                        p.set("stop", kaydir(p.get("stop"), KAYMA))
                not_ = "yeni; kaynak 3 saat erken yazmis, saatler duzeltildi"
            if not satirlar:
                satirlar, not_ = tasinan(kimlik, True), "onceki dosyadan"
            adaylar.append((kimlik, kayit, satirlar, not_, True))
        # Onceki dosyada olup kaynaktan cikmis kanallar: kalan satirlari eskiyene kadar tasinir.
        for kimlik, kayit in eski_kanallar.items():
            if kimlik not in sabit and kimlik not in kanallar:
                adaylar.append((kimlik, kayit, tasinan(kimlik, True), "onceki dosyadan", False))
    else:
        for kimlik, kayit in eski_kanallar.items():
            if kimlik not in sabit:
                adaylar.append((kimlik, kayit, tasinan(kimlik, not hafif), "onceki dosyadan", False))

    kap = ET.Element("tv")  # kanal kayitlari gecici olarak burada toplanir
    tum_satirlar, satirlar_rapor, yeni_satir, bos = [], [], 0, 0
    en_uzak = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
    for kimlik, kayit, satirlar, not_, kaynaktan in adaylar:
        gorulen, tekil = set(), []
        for p in satirlar:
            ayirt = (p.get("start"), p.get("stop"), (p.findtext("title") or ""))
            if ayirt in gorulen:
                continue
            gorulen.add(ayirt)
            tekil.append(p)
        if not tekil:
            bos += 1
            continue
        tekil.sort(key=lambda p: zaman(p.get("start")) or en_uzak)
        adlar = []
        if kaynaktan:
            adlar = [temiz_ad(dn.text) for dn in kayit.findall("display-name")]
        kanal = kanal_ekle(kap, kimlik, adlar, kayit)
        if not_.startswith("yeni"):
            yeni_satir += len(tekil)
        tum_satirlar.extend(tekil)
        gorunen = kanal.findtext("display-name") or kimlik
        satirlar_rapor.append("  %-26s %-24s %4d satir%s" % (
            kimlik, gorunen[:24], len(tekil), "" if not_ == "yeni" else " (" + not_ + ")"))

    if okundu:
        durum = "kaynaktan okundu"
    elif hafif:
        durum = "ara calisma; onceki dosyadaki satirlar oldugu gibi tasindi"
    else:
        durum = "kaynak acilamadi; onceki dosyadaki satirlar tasindi"
    rapor.append("")
    rapor.append("[open-epg Turkiye: diger butun kanallar] %d kanal, %d satir (%s)" % (
        len(kap), len(tum_satirlar), durum))
    rapor.extend(satirlar_rapor)
    if haric:
        rapor.append("  disarida tutulan, listede zaten var (%d): %s" % (len(haric), ", ".join(haric)))
    if bos:
        rapor.append("  satiri olmadigi icin yazilmayan: %d kanal" % bos)
    return list(kap), tum_satirlar, yeni_satir


def utc_yaz(an):
    """Tarih-saati XMLTV bicimine cevirir (UTC, open-epg satirlariyla ayni yazilis)."""
    return an.astimezone(dt.timezone.utc).strftime("%Y%m%d%H%M%S") + " +0000"


def yedek_doldur(toplu_kanallar, toplu_programlar, yedek, eski, simdi, rapor):
    """Satirlari ileriye ulasmayan "diger" kanallari ikinci kaynaktan tamamlar; eklenen satir sayisini verir.

    yedek: (kaynak adi, kanal kayitlari, satirlar) ya da ikinci kaynak bu calismada okunamadiysa None.
    Okunamadiysa, onceki dosyada ayni kanal icin daha once eklenmis ileri tarihli satirlar tasinir.
    Kanalin kendi satirlarina dokunulmaz; yalniz son satirinin bitisinden sonra baslayanlar eklenir.
    toplu_programlar yerinde guncellenir, eklenen satirlar kanalin kendi satirlarinin hemen ardina girer.
    """
    ufuk = simdi + YEDEK_UFUK
    son = {}
    for p in toplu_programlar:
        bit = zaman(p.get("stop")) or zaman(p.get("start"))
        if bit is not None and (p.get("channel") not in son or bit > son[p.get("channel")]):
            son[p.get("channel")] = bit

    def ileri_sayisi(satirlar):
        return sum(1 for p in satirlar if (zaman(p.get("stop")) or zaman(p.get("start")) or simdi) > simdi)

    havuz, yedek_satir = {}, {}
    kaynak_adi = next((k["ad"] for k in KAYNAKLAR if k.get("yedek_havuz")), "ikinci kaynak")
    if yedek:
        kaynak_adi, yedek_kanal, yedek_satir = yedek
        for kimlik, kayit in yedek_kanal.items():
            ileri = ileri_sayisi(yedek_satir.get(kimlik) or [])
            if not ileri:
                continue
            adlar = [kimlik] + [(dn.text or "") for dn in kayit.findall("display-name")]
            for a in {anahtar(m) for m in adlar} - {""}:
                # ayni ada iki kimlik denk gelirse (TRT.1.tr, TRT.1.HD.tr) ileri satiri cok olan, esitse ilki
                if a not in havuz or ileri > havuz[a][0]:
                    havuz[a] = (ileri, kimlik)

    ekler, satirlar_rapor, karsiliksiz, geride = {}, [], [], 0
    for kanal in toplu_kanallar:
        kimlik = kanal.get("id")
        bitis = son.get(kimlik)
        if bitis is None or bitis >= ufuk:
            continue
        geride += 1
        adlar = [(dn.text or "").strip() for dn in kanal.findall("display-name")]
        gorunen = adlar[0] if adlar and adlar[0] else kimlik
        if yedek:
            hedef = YEDEK_ESLEME.get(kimlik)
            if not hedef or not ileri_sayisi(yedek_satir.get(hedef) or []):
                hedef = None
                for a in [anahtar(m) for m in [kimlik] + adlar]:
                    if a in havuz:
                        hedef = havuz[a][1]
                        break
            adaylar, nereden = (yedek_satir.get(hedef) or [], hedef) if hedef else ([], None)
        else:
            adaylar, nereden = eski.get(kimlik, []), "onceki dosyadan"
        yeni, gorulen = [], set()
        for p in adaylar:
            bas = zaman(p.get("start"))
            if bas is None or bas < bitis:
                continue
            bit = zaman(p.get("stop"))
            ayirt = (bas, bit, p.findtext("title") or "")
            if ayirt in gorulen:
                continue
            gorulen.add(ayirt)
            k = copy.deepcopy(p)
            k.set("channel", kimlik)
            k.set("start", utc_yaz(bas))
            if bit is not None:
                k.set("stop", utc_yaz(bit))
            yeni.append((bas, k))
        yeni.sort(key=lambda c: c[0])
        yeni = [k for _, k in yeni]
        if not ileri_sayisi(yeni):
            karsiliksiz.append("%s (%s)" % (kimlik, gorunen))
            continue
        ekler[kimlik] = yeni
        satirlar_rapor.append("  %-26s %-24s open-epg son: %s  +%3d satir (%s)  ->  %s" % (
            kimlik, gorunen[:24], utc_yaz(bitis), len(yeni), nereden, yeni[-1].get("stop") or yeni[-1].get("start")))

    eklenen = sum(len(v) for v in ekler.values())
    if ekler:
        kalan, liste = dict(ekler), []
        for i, p in enumerate(toplu_programlar):
            liste.append(p)
            kimlik = p.get("channel")
            sonraki = toplu_programlar[i + 1].get("channel") if i + 1 < len(toplu_programlar) else None
            if sonraki != kimlik and kimlik in kalan:
                liste.extend(kalan.pop(kimlik))
        toplu_programlar[:] = liste
    if geride:
        rapor.append("[ikinci kaynak: %s] open-epg'de satirlari %d saat icinde biten %d kanal var; %d'i dolduruldu (+%d satir)%s" % (
            kaynak_adi, int(YEDEK_UFUK.total_seconds() // 3600), geride, len(ekler), eklenen,
            "" if yedek else " (ikinci kaynak okunamadi; onceki dosyadaki ileri tarihli satirlar tasindi)"))
        rapor.extend(satirlar_rapor)
        if karsiliksiz:
            rapor.append("  ikinci kaynakta karsiligi olmayan, bos kalan (%d): %s" % (len(karsiliksiz), ", ".join(karsiliksiz)))
        rapor.append("")
    return eklenen


def sigdir(tv, toplu_kanallar, toplu_programlar, simdi, rapor):
    """Acilmis dosyayi BOYUT_SINIRI'nin altinda tutar; yazilacak veriyi, kalan toplu kanallari ve satirlari verir.

    Sinirin altindaysa hicbir seye dokunmaz. Ustundeyse yalniz open-epg'nin diger kanallarinin
    satirlarindan atar: once bitmis yayinlar (en eskisi once), sonra en ileri tarihli satirlar.
    Butun satirlari atilan bir kanalin kaydi da yazilmaz (satiri olmayan kanal bu dosyada yer almaz).
    """
    def yaz():
        ET.indent(tv, space=" ")
        return ET.tostring(tv, encoding="utf-8", xml_declaration=True)

    veri = yaz()
    ilk_boyut = len(veri)
    if ilk_boyut <= BOYUT_SINIRI or not toplu_programlar:
        if ilk_boyut > BOYUT_SINIRI:
            rapor.append("[boyut siniri] UYARI: acilmis dosya %d bayt, sinir %d bayt; atilabilecek satir yok."
                         % (ilk_boyut, BOYUT_SINIRI))
        return veri, toplu_kanallar, toplu_programlar

    def sira(p):
        bas = zaman(p.get("start"))
        if bas is None:
            return (0, 0.0)
        bit = zaman(p.get("stop")) or bas
        if bit <= simdi:
            return (0, bas.timestamp())
        return (1, -bas.timestamp())

    adaylar = sorted(toplu_programlar, key=sira)
    atilan, bitmis, ileri, konum = set(), 0, 0, 0
    while len(veri) > BOYUT_SINIRI and konum < len(adaylar):
        fazla, kazanc = len(veri) - BOYUT_SINIRI, 0
        while konum < len(adaylar) and kazanc < fazla:
            p = adaylar[konum]
            konum += 1
            kazanc += len(ET.tostring(p, encoding="utf-8"))
            atilan.add(id(p))
            if sira(p)[0] == 0:
                bitmis += 1
            else:
                ileri += 1
        tv[:] = [e for e in tv if id(e) not in atilan]
        veri = yaz()
    kalan = [p for p in toplu_programlar if id(p) not in atilan]
    dolu = {p.get("channel") for p in kalan}
    bos = {id(k) for k in toplu_kanallar if k.get("id") not in dolu}
    kalan_kanallar = [k for k in toplu_kanallar if id(k) not in bos]
    if bos:
        tv[:] = [e for e in tv if id(e) not in bos]
        veri = yaz()
    rapor.append("[boyut siniri] Acilmis dosya %d bayt olacakti, sinir %d bayt. open-epg'nin diger kanallarindan "
                 "%d satir yazilmadi (%d'i bitmis yayin, %d'i en ileri tarihli)%s. Yazilan dosya %d bayt.%s"
                 % (ilk_boyut, BOYUT_SINIRI, len(atilan), bitmis, ileri,
                    "; satiri kalmayan %d kanalin kaydi da yazilmadi" % len(bos) if bos else "", len(veri),
                    "" if len(veri) <= BOYUT_SINIRI else " UYARI: dosya hala sinirin ustunde."))
    rapor.append("")
    return veri, kalan_kanallar, kalan


def main():
    simdi = simdiki_an()
    eski, eski_kanallar = onceki_cikti()
    tv = ET.Element("tv", {"generator-info-name": "epg-birlestir"})
    tum_programlar = []
    rapor = ["Son calisma (UTC): " + simdi.strftime("%Y-%m-%d %H:%M")
             + (" (ara calisma: yalniz web sayfalari okundu)" if HAFIF else ""), ""]
    yeni_satir = 0
    kopya_kanal = 0
    es_kanal = 0
    toplu_kanallar, toplu_programlar = [], []
    epgx_yedek_havuzu = {}
    yedek = None  # ikinci kaynak: (ad, kanal kayitlari, satirlar); okunamadiysa None kalir

    for kaynak in KAYNAKLAR:
        istenen = kaynak["kanallar"]
        tur = kaynak.get("tur")
        kanallar, programlar, hata, bilgi = {}, {k: [] for k in istenen}, None, ""
        yol, sil = None, False
        atlandi = HAFIF and not tur  # ara calismada XMLTV dosyalari indirilmez
        if not atlandi:
            try:
                yol, sil = indir(kaynak["adres"])
                if tur == "sporekrani":
                    kanallar, programlar, bilgi = sporekrani_oku(yol, istenen)
                elif tur == "sporekrani_kanalli":
                    kanallar, programlar, bilgi = sporekrani_kanalli_oku(yol, istenen)
                elif tur == "tvmail":
                    kanallar, programlar, bilgi = tvmail_oku(yol, istenen)
                    ek_mac_adres = kaynak.get("ek_mac_adres")
                    if ek_mac_adres:
                        ek_yol, ek_sil = None, False
                        try:
                            ek_yol, ek_sil = indir(ek_mac_adres)
                            _, ek_prog, _ = livesoccertv_oku(ek_yol, istenen)
                            for k_id in istenen:
                                programlar[k_id], ek_sayi = katman_birlestir(
                                    programlar.get(k_id, []), ek_prog.get(k_id, []), k_id)
                                if ek_sayi:
                                    bilgi += ", LiveSoccerTV'den +%d gelecek mac" % ek_sayi
                        except Exception:
                            pass
                        finally:
                            if ek_sil and ek_yol and os.path.exists(ek_yol):
                                os.remove(ek_yol)
                elif tur == "livesoccertv":
                    kanallar, programlar, bilgi = livesoccertv_oku(yol, istenen)
                else:
                    yedek_oku = kaynak.get("yedek_oku") or ()
                    kanallar, okunan = oku(yol, istenen, hepsi=bool(kaynak.get("toplu") or kaynak.get("yedek_havuz")),
                                           ek_kimlikler=yedek_oku)
                    for yk in yedek_oku:
                        if okunan.get(yk):
                            epgx_yedek_havuzu[yk] = okunan[yk]
                    programlar = okunan
                    if kaynak.get("yedek_havuz"):
                        yedek = (kaynak["ad"], kanallar, okunan)
            except Exception as e:  # kaynak acilmadiysa digerleriyle devam et
                hata = "%s: %s" % (type(e).__name__, e)
            finally:
                if sil and yol and os.path.exists(yol):
                    os.remove(yol)
        if atlandi:
            durum = "atlandi (ara calisma; onceki dosyadaki satirlar tasindi)"
        elif hata:
            durum = "ACILAMADI (" + hata + ")"
        else:
            durum = "tamam" + (" (" + bilgi + ")" if bilgi else "")
        rapor.append("[%s] %s" % (kaynak["ad"], durum))

        for kimlik, ad in istenen.items():
            satirlar = programlar.get(kimlik) or []
            not_ = "yeni"
            if kimlik in KAYMA_DENETIMI and uc_saat_erken_mi(satirlar):
                for p in satirlar:
                    p.set("start", kaydir(p.get("start"), KAYMA))
                    if p.get("stop"):
                        p.set("stop", kaydir(p.get("stop"), KAYMA))
                not_ = "yeni; kaynak 3 saat erken yazmis, saatler duzeltildi"
            sinir = simdi - dt.timedelta(days=ESKI_SATIR_GUN)
            yedek_anahtar = kaynak.get("epgx_yedek")
            yedek_satirlar = epgx_yedek_havuzu.get(yedek_anahtar, []) if yedek_anahtar else []

            if tur in ("sporekrani_kanalli", "livesoccertv") and not hata:
                # Mac kanali: bos olmasi olagandir. Baslamis maclar onceki dosyadan tasinir.
                yeni_satir += len(satirlar)
                tasinan = baslamis_olanlar(eski.get(kimlik, []), satirlar, simdi, sinir)
                notlar = []
                if tasinan:
                    notlar.append("%d baslamis mac onceki dosyadan" % len(tasinan))
                satirlar = tasinan + satirlar
                # epgx.net uzerindeki yedek kimlik (ornek: cbc-sport) veri basmaya baslarsa bos saatleri tamamla
                if yedek_satirlar:
                    satirlar, ek_y = katman_birlestir(satirlar, yedek_satirlar, kimlik)
                    if ek_y:
                        yeni_satir += ek_y
                        notlar.append("epgx.net'ten +%d satir" % ek_y)
                elif HAFIF and eski.get(kimlik):
                    # Ara calismada onceki tam calismadan kalan epgx satirlari varsa silinmesin
                    gelecek_eski = [p for p in eski.get(kimlik, []) if (zaman(p.get("stop")) or simdi) > simdi]
                    satirlar, ek_e = katman_birlestir(satirlar, gelecek_eski, kimlik)
                    if ek_e:
                        notlar.append("onceki dosyadan +%d satir" % ek_e)
                if not satirlar:
                    not_ = "mac yok"
                elif notlar:
                    not_ = "%d yeni, %s" % (len(programlar.get(kimlik) or []), ", ".join(notlar))
            elif satirlar:
                yeni_satir += len(satirlar)
                if tur == "tvmail" and HAFIF and eski.get(kimlik):
                    # Ara calismada gelecek gunlerin onceden yazilmis satirlari korunsun
                    gelecek_eski = [p for p in eski.get(kimlik, []) if (zaman(p.get("start")) or simdi) > simdi]
                    satirlar, _ = katman_birlestir(satirlar, gelecek_eski, kimlik)
            elif yedek_satirlar:
                satirlar = [copy.deepcopy(p) for p in yedek_satirlar]
                for p in satirlar:
                    p.set("channel", kimlik)
                yeni_satir += len(satirlar)
                not_ = "epgx.net yedeginden"
            else:
                satirlar = [p for p in eski.get(kimlik, [])
                            if (zaman(p.get("stop")) or zaman(p.get("start")) or simdi) >= sinir]
                not_ = "onceki dosyadan" if satirlar else "BOS"

            kaynak_kanal = kanallar.get(kimlik)
            if kaynak_kanal is None and atlandi:
                kaynak_kanal = eski_kanallar.get(kimlik)  # logo ve ek adlar kaybolmasin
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
                rapor.append("  %-22s %-20s %4d satir (%s)  %s  ->  %s" % (kimlik, ad, len(tekil), not_, ilk, son))
            else:
                rapor.append("  %-22s %-20s    0 satir (%s)" % (kimlik, ad, "mac yok" if not_ == "mac yok" else "BOS"))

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

            # ayni akisi kanalin baska kimlikleriyle de yaz
            esler = ES_KIMLIK.get(kimlik, [])
            for es in esler:
                kanal_ekle(tv, es, [ad] + EK_ADLAR.get(kimlik, []), kaynak_kanal)
                tum_programlar.extend(kopyala(tekil, es))
                es_kanal += 1
            if esler:
                rapor.append("  + ayni %d satir su kimlikle de yazildi: %s" % (len(tekil), ", ".join(esler)))

        # ayni dosyadaki diger butun kanallar
        if kaynak.get("toplu"):
            ek_kanallar, ek_satirlar, ek_yeni = toplu_ekle(
                kanallar, programlar, istenen, not atlandi and not hata, HAFIF,
                eski, eski_kanallar, simdi, rapor)
            toplu_kanallar.extend(ek_kanallar)
            toplu_programlar.extend(ek_satirlar)
            yeni_satir += ek_yeni
        rapor.append("")

    if not tum_programlar and not toplu_programlar:
        print("\n".join(rapor))
        print("Hicbir kanal icin satir yok; eski dosyaya dokunulmadi.", file=sys.stderr)
        return 1

    # open-epg'nin ileriye dogru satir vermedigi kanallar ikinci kaynaktan tamamlanir (yalniz tam calismada;
    # ara calismada onceki dosyadaki satirlar, daha once eklenenlerle birlikte, oldugu gibi tasinmistir).
    if not HAFIF:
        yeni_satir += yedek_doldur(toplu_kanallar, toplu_programlar, yedek, eski, simdi, rapor)

    # Kanal kayitlari: once listelerdeki kanallar, sonra open-epg'nin diger kanallari.
    # Satirlar: once diger kanallar (ara calismalarda degismez), sonra listelerdeki kanallar;
    # en sik degisen sayfa kaynaklari en sonda kalir, boylece ara calismalarda dosyanin basi ayni kalir.
    for k in toplu_kanallar:
        tv.append(k)
    for p in toplu_programlar:
        tv.append(p)
    for p in tum_programlar:
        tv.append(p)
    temizle(tv)
    veri, toplu_kanallar, toplu_programlar = sigdir(tv, toplu_kanallar, toplu_programlar, simdi, rapor)
    with open(CIKTI, "wb") as f:
        f.write(veri)
    with gzip.GzipFile(CIKTI_GZ, "wb", mtime=0) as f:
        f.write(veri)

    rapor.append("Toplam: %d kanal (%d'i numarali kopya, %d'i es kimlik, %d'i open-epg'nin diger kanallari), "
                 "%d satir (kaynaklardan %d yeni)" % (
                     len(tv.findall("channel")), kopya_kanal, es_kanal, len(toplu_kanallar),
                     len(tum_programlar) + len(toplu_programlar), yeni_satir))
    rapor.append("Acilmis dosya: %d bayt (sinir %d bayt)" % (len(veri), BOYUT_SINIRI))
    with open(DURUM, "w", encoding="utf-8") as f:
        f.write("\n".join(rapor) + "\n")
    print("\n".join(rapor))
    return 0


if __name__ == "__main__":
    sys.exit(main())
