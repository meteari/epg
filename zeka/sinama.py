#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Deneme: Viewmosa TV uygulamasinin "cumleyle arama" istegi, uygulamanin gonderdigi bicimde
(ham HTTPS, ayni basliklar ve ayni govde) gercek API'ye gonderilir; sonuc zeka/sinama.txt'ye yazilir.
Uygulama TV'de SDK kullanmadigi icin bu dosya da bilerek SDK kullanmaz: sinanan sey o istek bicimidir.
Anahtar yalnizca ortam degiskeninden okunur ve hicbir yere yazilmaz. Yalniz deneme dalinda durur.
"""
import json
import os
import sys
import urllib.error
import urllib.request

KLASOR = os.path.dirname(os.path.abspath(__file__))
SURUM = "2026-10-21"
YEDEK = "server-side-fallback-2026-07-01"
SISTEM = "Viewmosa adlı bir Android TV uygulamasının arama yardımcısısın. İzleyici kumandayla kısa bir cümle yazar; sen o cümleyi, uygulamanın izleyicinin kendi listelerinde çalıştıracağı bir arama planına çevirirsin. Yanıtını izleyici değil uygulama okur.\n\nBilmen gerekenler:\n- İzleyicinin kanal, film ve dizi listelerini göremezsin. Bugünün yayın akışını ve maç programını da bilmezsin. Bu yüzden saat, tarih, skor ya da \"şu kanalda yayınlanıyor\" gibi kesin bir bilgi verme; uygulama bunları kendi rehberinde arar ve bulduğunu gösterir.\n- Sağlayıcı listelerinde bir yapım bazen Türkçe adıyla, bazen özgün adıyla yer alır. Uygulama adları birebir karşılaştırır; bu yüzden adları yaygın ve tam yazılışıyla ver.\n\nAlanlar:\n- kind: izleyici film arıyorsa \"movie\", dizi arıyorsa \"series\", bir TV kanalı arıyorsa \"channel\", bir maç, takım ya da spor karşılaşması soruyorsa \"match\", hiçbiri değilse \"other\".\n- titles: film ve dizi isteklerinde isteğe uyan gerçek yapımlar, en uygun olan başta, en çok 30 tane. İzleyici belirli bir yapımı tarif ediyorsa önce onu, sonra benzerlerini yaz. name: Türkiye'de bilinen adı. alt: özgün adı; name ile aynıysa boş bırak. year: ilk gösterim yılı; emin değilsen 0. Film ve dizi dışındaki isteklerde boş liste.\n- channels: kanal isteklerinde aranan kanalların, maç isteklerinde o karşılaşmayı Türkiye'de ya da izleyicinin sözünü ettiği ülkede genellikle yayınlayan kanalların adları; TV listelerinde yazıldığı gibi kısa (\"beIN Sports 1\", \"TRT Spor\", \"S Sport\"), en çok 8 tane. Emin değilsen boş liste.\n- teams: maç isteklerinde takım ya da sporcu adları, spor rehberlerinde yazıldığı biçimde. Yaygın ikinci bir yazımı varsa onu da ekle (\"Fenerbahçe\" ile \"Fenerbahce\", \"Bayern Münih\" ile \"Bayern Munich\"). Öbür isteklerde boş liste.\n- say: izleyiciye gösterilecek tek kısa Türkçe cümle, en çok 70 karakter: neyi aradığını söyle (\"90'ların Türk komedileri aranıyor\"). İstek bu uygulamanın bulabileceği bir şey değilse, bunun yerine ne yazabileceğini bir cümleyle söyle."
SEMA = {"type": "object", "additionalProperties": False, "required": ["kind", "say", "titles", "channels", "teams"], "properties": {"kind": {"type": "string", "enum": ["movie", "series", "channel", "match", "other"]}, "say": {"type": "string"}, "titles": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "alt", "year"], "properties": {"name": {"type": "string"}, "alt": {"type": "string"}, "year": {"type": "integer"}}}}, "channels": {"type": "array", "items": {"type": "string"}}, "teams": {"type": "array", "items": {"type": "string"}}}}
SORULAR = [
    ("Film", "Bugün: 30 Aralık 2026 Çarşamba\nAçık sekme: Film\nİzleyicinin yazdığı: 90'lardan türk komedi filmleri"),
    ("Kanal", "Bugün: 30 Aralık 2026 Çarşamba\nAçık sekme: Kanal\nİzleyicinin yazdığı: galatasaray maçı hangi kanalda"),
    ("Tümü", "Bugün: 30 Aralık 2026 Çarşamba\nAçık sekme: Tümü\nİzleyicinin yazdığı: uzayda geçen zaman yolculuklu film christopher nolan"),
    # TV'de arama penceresi cogu zaman "Kanal" sekmesinde acilir: film cumlesi o sekmeden de film olarak anlasilmali.
    ("Kanal", "Bugün: 30 Aralık 2026 Çarşamba\nAçık sekme: Kanal\nİzleyicinin yazdığı: uzayda geçen zaman yolculuklu film"),
]


def istek(yol, anahtar, govde=None, beta=None):
    basliklar = {"x-api-key": anahtar, "anthropic-version": SURUM, "User-Agent": "Viewmosa/1.74.0", "Accept": "application/json"}
    if beta:
        basliklar["anthropic-beta"] = beta
    veri = None
    if govde is not None:
        veri = json.dumps(govde).encode("utf-8")
        basliklar["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request("https://api.anthropic.com" + yol, data=veri, headers=basliklar), timeout=120) as y:
            return y.status, json.loads(y.read().decode("utf-8"))
    except urllib.error.HTTPError as hata:
        try:
            return hata.code, json.loads(hata.read().decode("utf-8"))
        except ValueError:
            return hata.code, {}
    except Exception as hata:
        return -1, {"error": {"type": type(hata).__name__, "message": ""}}


def main():
    anahtar = os.environ.get("ANTHROPIC_API_KEY")
    if not anahtar:
        print("ANTHROPIC_API_KEY yok: deneme atlandi.")
        return 0
    rapor = []
    kod, veri = istek("/v1/models?limit=1", anahtar)
    rapor.append("Anahtar denetimi (GET /v1/models): HTTP %s" % kod)
    if kod != 200:
        rapor.append("  " + str(veri.get("error", {}).get("type")) + ": " + str(veri.get("error", {}).get("message"))[:200])
    for yedekli in (True, False):
        for sekme, soru in SORULAR if yedekli else SORULAR[:1]:
            govde = {"model": "claude-fable-5-2", "max_tokens": 3000, "system": SISTEM,
                     "messages": [{"role": "user", "content": soru}],
                     "output_config": {"effort": "low", "format": {"type": "json_schema", "schema": SEMA}}}
            if yedekli:
                govde["fallbacks"] = "default"
            kod, veri = istek("/v1/messages", anahtar, govde, YEDEK if yedekli else None)
            rapor.append("")
            rapor.append("Cumleyle arama (%s, yedek model listesi %s): HTTP %s" % (sekme, "acik" if yedekli else "kapali", kod))
            rapor.append("  soru: " + soru.splitlines()[-1])
            if kod != 200:
                rapor.append("  " + str(veri.get("error", {}).get("type")) + ": " + str(veri.get("error", {}).get("message"))[:300])
                continue
            kullanim = veri.get("usage", {})
            rapor.append("  model: %s, durma nedeni: %s, girdi %s, cikti %s belirtec" % (
                veri.get("model"), veri.get("stop_reason"), kullanim.get("input_tokens"), kullanim.get("output_tokens")))
            rapor.append("  bloklar: " + ", ".join(str(b.get("type")) for b in veri.get("content", [])))
            metin = ""
            for blok in veri.get("content", []):
                if blok.get("type") == "text":
                    metin = blok.get("text", "")
            try:
                plan = json.loads(metin)
                rapor.append("  kind: %s | say: %s" % (plan.get("kind"), plan.get("say")))
                rapor.append("  titles (%d): " % len(plan.get("titles", [])) + "; ".join(
                    "%s / %s (%s)" % (t.get("name"), t.get("alt"), t.get("year")) for t in plan.get("titles", [])[:12]))
                rapor.append("  channels: " + ", ".join(plan.get("channels", [])))
                rapor.append("  teams: " + ", ".join(plan.get("teams", [])))
            except ValueError:
                rapor.append("  JSON okunamadi: " + metin[:200])
    with open(os.path.join(KLASOR, "sinama.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(rapor) + "\n")
    print("\n".join(rapor))
    return 0


if __name__ == "__main__":
    sys.exit(main())
