"""每日更新網站資料。只用 Python 內建功能，不必安裝套件，也不需要金鑰。
資料來源皆為開放資料：證交所 OpenAPI、櫃買中心 OpenAPI、政府資料開放平臺 11109、GDELT。"""
import csv, datetime as dt, io, json, pathlib, re, ssl, sys, time, urllib.parse, urllib.request

DATA = pathlib.Path(__file__).parent / 'data'
SHARDS, KEEP_PRICE, KEEP_FUND = 20, 250, 130
CODE = re.compile(r'^[0-9]{4,6}[A-Z]?$')

def get(url, tries=3):
    ctx = ssl.create_default_context()          # 仍會驗證憑證，只放寬新版 Python 的格式檢查
    ctx.verify_flags &= ~getattr(ssl, 'VERIFY_X509_STRICT', 0)
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0 (personal finance site)'})
            with urllib.request.urlopen(req, timeout=60, context=ctx) as r:
                return r.read().decode('utf-8-sig')
        except Exception:
            if i == tries - 1: raise
            time.sleep(10 * (i + 1))

def read(name, default):
    p = DATA / name
    return json.loads(p.read_text('utf-8').split('=\n', 1)[1].rstrip(';\n')) if p.exists() else default

def write(name, var, obj):
    (DATA / name).write_text(f'{var}=\n' + json.dumps(obj, ensure_ascii=False, separators=(',', ':')) + ';\n', 'utf-8')

def day(s):
    """民國 1151223、115/12/23 或西元 20261223 -> 2026-12-23"""
    s = re.sub(r'\D', '', str(s))
    y, md = int(s[:-4]), s[-4:]
    return dt.date(y + 1911 if y < 1000 else y, int(md[:2]), int(md[2:])).isoformat()

def num(s):
    try: return float(str(s).replace(',', ''))
    except ValueError: return None

def shard(code): return int(re.sub(r'\D', '', code)) % SHARDS

# ---------- 股價：rows = [(代號, 名稱, 市場, 日期, 開, 高, 低, 收, 成交張數, 官方漲跌價差或 None)] ----------
def merge_prices(rows):
    shards, prev = {}, {}
    for i in range(SHARDS): shards[i] = read(f'k{i}.js', {})
    for code, name, mkt, d, o, h, l, c, v, chg in rows:
        if None in (o, h, l, c) or min(o, h, l, c) <= 0 or h < l: continue
        s = shards[0 if code == 'IX0001' else shard(code)].setdefault(code, {'n': name, 'm': mkt, 'k': []})
        if name: s['n'] = name
        bar = [d, o, h, l, c, v]
        if chg is not None: prev[code, d] = round(c - chg, 2)   # 官方參考價，除權息日才不會算錯
        s['k'] = sorted([b for b in s['k'] if b[0] != d] + [bar])[-KEEP_PRICE:]
    index = []
    for i, part in shards.items():
        write(f'k{i}.js', f'(window.K??={{}})[{i}]', part)
        for code, s in part.items():
            k = s['k']
            index.append([code, s['n'], s['m'], i, k[-1][0], k[-1][4], prev.get((code, k[-1][0])) or (k[-2][4] if len(k) > 1 else None), k[-1][5]])
    index.sort()
    write('stocks.js', 'window.STOCKS', index)
    return len(index)

def twse():
    return [(r['Code'], r['Name'], 'TWSE', day(r['Date']), num(r['OpeningPrice']), num(r['HighestPrice']), num(r['LowestPrice']), num(r['ClosingPrice']), round((num(r['TradeVolume']) or 0) / 1000), num(r['Change']))
            for r in json.loads(get('https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL')) if CODE.match(r['Code'])]

def tpex():
    return [(r['SecuritiesCompanyCode'], r['CompanyName'], 'TPEX', day(r['Date']), num(r['Open']), num(r['High']), num(r['Low']), num(r['Close']), round((num(r['TradingShares']) or 0) / 1000), num(r['Change']))
            for r in json.loads(get('https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes')) if CODE.match(r['SecuritiesCompanyCode'])]

def taiex():
    out = []
    for r in json.loads(get('https://openapi.twse.com.tw/v1/indicesReport/MI_5MINS_HIST')):
        d, o, h, l, c = list(r.values())[:5]    # 欄位順序：日期、開盤、最高、最低、收盤
        out.append(('IX0001', '加權指數', 'TWSE', day(d), num(o), num(h), num(l), num(c), 0, None))
    return out

# ---------- 基金淨值 ----------
def merge_funds(texts):
    old = read('funds.js', {'dates': [], 'f': []})
    f = {x[0]: [x[1], x[2], x[3], dict(p for p in zip(old['dates'], x[4]) if p[1])] for x in old['f']}
    for t in texts:
        for r in csv.DictReader(io.StringIO(t.lstrip('\ufeff'))):
            v = num(r.get('基金淨值'))
            if not v or not r.get('基金統編'): continue
            x = f.setdefault(r['基金統編'], ['', '', '', {}])
            x[0], x[1], x[2] = r['基金名稱'].strip(), r['公司名稱'].strip(), r['幣別'].strip()
            x[3][day(r['日期'])] = v
    dates = sorted({d for x in f.values() for d in x[3]})[-KEEP_FUND:]
    rows = [[k, x[0], x[1], x[2], [x[3].get(d, 0) for d in dates]] for k, x in sorted(f.items()) if any(d in x[3] for d in dates)]
    write('funds.js', 'window.FUNDS', {'dates': dates, 'f': rows})
    return len(rows)

# ---------- 新聞索引（只存標題、來源與連結） ----------
MEDIA = ('udn.com', 'chinatimes.com', 'ctee.com.tw', 'cna.com.tw', 'ltn.com.tw', 'setn.com', 'ustv.com.tw', 'cnyes.com', 'moneydj.com', 'technews.tw',
         'businesstoday.com.tw', 'businessweekly.com.tw', 'cw.com.tw', 'ettoday.net', 'tvbs.com.tw', 'taipeitimes.com', 'focustaiwan.tw', 'digitimes.com',
         'cnbc.com', 'marketwatch.com', 'theguardian.com', 'apnews.com', 'fortune.com')
SPAM = re.compile('借錢|借貸|二胎|貸款率利|小額貸|當舖|搜尋結果|娛樂城')

def ok_news(title, site):
    """只收新聞媒體，排除部落格、論壇、評論區與廣告標題"""
    return (any(site == m or site.endswith('.' + m) for m in MEDIA)
            and not re.match(r'(blog|talk|forum|classic-blog)\.', site) and not SPAM.search(title))

def news():
    limit = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3)).strftime('%Y-%m-%dT%H:%M:%SZ')
    old = [n for n in read('news.js', []) if ok_news(n['title'], n['site']) and n['t'] >= limit]
    seen, out = {n['title'] for n in old}, []
    for q in ('("stock market" OR "federal reserve" OR inflation OR semiconductor) sourcelang:english (domain:cnbc.com OR domain:marketwatch.com OR domain:theguardian.com OR domain:apnews.com OR domain:fortune.com)',
              '("stock market" OR "central bank" OR semiconductor) sourcecountry:taiwan'):
        time.sleep(8)
        try: arts = json.loads(get('https://api.gdeltproject.org/api/v2/doc/doc?' + urllib.parse.urlencode({'query': q, 'mode': 'artlist', 'maxrecords': 60, 'format': 'json', 'timespan': '2d', 'sort': 'datedesc'}))).get('articles', [])
        except Exception as e: print('  新聞其中一組查詢失敗', e); continue
        for a in arts:
            t = a['title'].strip()
            if t in seen or not a['url'].startswith('http') or not ok_news(t, a['domain']): continue
            seen.add(t)
            s = a['seendate']
            out.append({'title': t, 'link': a['url'], 'src': 'GDELT', 'site': a['domain'], 't': f'{s[:4]}-{s[4:6]}-{s[6:8]}T{s[9:11]}:{s[11:13]}:00Z'})
    out = sorted(out + old, key=lambda n: n['t'], reverse=True)[:120]
    write('news.js', 'window.NEWS', out)     # 沒有新資料時，也會把舊資料中的廣告清掉
    return len(out)

def main():
    failed, rows = 0, []
    for name, job in (('上市股票', twse), ('上櫃股票', tpex), ('加權指數', taiex)):
        try: got = job(); rows += got; print(name, len(got), '筆')
        except Exception as e: failed += 1; print(name, '失敗：', e)
    if rows: print('股票共', merge_prices(rows), '檔')
    for name, job in (('基金', lambda: merge_funds([get('https://www.sitca.org.tw/MemberK0000/F/03/nav.csv')])), ('新聞', news)):
        try: print(name, job(), '筆')
        except Exception as e: failed += 1; print(name, '失敗：', e)
    write('meta.js', 'window.META', {'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')})
    sys.exit(1 if failed == 5 else 0)

if __name__ == '__main__': main()
