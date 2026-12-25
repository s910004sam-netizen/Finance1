"""每日更新網站資料。只用 Python 內建功能，不必安裝套件，也不需要金鑰。
資料來源皆為開放資料：證交所 OpenAPI、櫃買中心 OpenAPI、政府資料開放平臺 11109、GDELT。"""
import csv, datetime as dt, io, json, os, pathlib, subprocess, tempfile, re, ssl, sys, time, urllib.parse, urllib.request
import xml.etree.ElementTree as ET

DATA = pathlib.Path(__file__).parent / 'data'
SHARDS, KEEP_PRICE, KEEP_FUND = 20, 250, 130
CODE = re.compile(r'^[0-9]{4,6}[A-Z]?$')

def get(url, tries=3, ua='Mozilla/5.0 (personal finance site)', data=None):
    ctx = ssl.create_default_context()          # 仍會驗證憑證，只放寬新版 Python 的格式檢查
    ctx.verify_flags &= ~getattr(ssl, 'VERIFY_X509_STRICT', 0)
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data and json.dumps(data).encode(), headers={'User-Agent': ua, **({'Content-Type': 'application/json'} if data else {})})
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
    index, etf = [], []
    for i, part in shards.items():
        write(f'k{i}.js', f'(window.K??={{}})[{i}]', part)
        for code, s in part.items():
            k = s['k']
            if code.startswith('00') and len(k) > 1: etf.append([code, s['n'], {b[0]: b[4] for b in k}])
            index.append([code, s['n'], s['m'], i, k[-1][0], k[-1][4], prev.get((code, k[-1][0])) or (k[-2][4] if len(k) > 1 else None), k[-1][5]])
    index.sort()
    write('stocks.js', 'window.STOCKS', index)
    dates = sorted({d for e in etf for d in e[2]})[-KEEP_FUND:]
    write('etf.js', 'window.ETFTW', {'dates': dates, 'f': [[c, n, [p.get(d, 0) for d in dates]] for c, n, p in sorted(etf, key=lambda e: e[0])]})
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

# ---------- 境外基金（集保結算所：基本資料 11639、淨值 11641，淨值只提供最近幾天，歷史靠每天累積） ----------
def backfill(f):
    """一次性補歷史：GitHub 專案 fund-database 每天保存同一份集保開放資料。重疊的數字要和官方一致才採用"""
    with tempfile.TemporaryDirectory() as t:
        git = lambda *a: subprocess.run(['git', *a], capture_output=True, text=True, check=True, timeout=300).stdout
        git('clone', '-q', '--shallow-since=2026-10-26', 'https://github.com/Owen1221111/fund-database', t)
        got, same, diff = {}, 0, 0
        for h in git('-C', t, 'log', '--reverse', '--format=%h', '--', 'data/funds-nav-latest.json').split():
            for c, r in json.loads(git('-C', t, 'show', h + ':data/funds-nav-latest.json'))['navData'].items():
                v = num(r['nav'])
                if c in f and v and v > 0 and day(r['date']) >= '2026-10-26': got.setdefault(c, {})[day(r['date'])] = v
    for c, days in got.items():
        for d, v in days.items():
            if d in f[c][1]: ok = abs(v - f[c][1][d]) < 1e-6 * v; same += ok; diff += not ok
    print('  境外歷史比對：一致', same, '不一致', diff)
    if same < 5000 or diff > same / 1000: raise RuntimeError('歷史資料和官方不一致，不採用')
    first = min(d for x in f.values() for d in x[1])
    for c, days in got.items():
        for d, v in days.items():
            if d < first: f[c][1][d] = v

def offshore():
    rows = lambda i: [{k.strip('\ufeff'): str(v or '').strip() for k, v in r.items()} for r in json.loads(get(f'https://openapi.tdcc.com.tw/v1/opendata/{i}'))]
    old = read('offshore.js', {'dates': [], 'f': []})
    f = {x[0]: [x[1:7], dict(p for p in zip(old['dates'], x[7]) if p[1] > 0)] for x in old['f']}
    try: base = {r['基金代碼']: r for r in rows('3-2')}
    except Exception as e: base = {}; print('  境外基金基本資料失敗', e)
    for r in rows('3-4'):
        v, c = num(r['基金淨值(金額)']), r['基金代碼']
        if not v or v <= 0 or not c: continue        # 官方以 -9999 代表沒有淨值
        b, x = base.get(c, {}), f.setdefault(c, [['', '', '', '', '', ''], {}])
        x[0] = [r['基金名稱'], r['總代理機構'] or x[0][1], r['計價幣別']] + ([b['基金種類'], b['投資區域'], b['風險收益等級']] if b else x[0][3:])
        x[1][day(r['日期'])] = v
    if len(old['dates']) < 25:
        try: backfill(f)
        except Exception as e: print('  境外歷史補齊失敗', e)
    dates = sorted({d for x in f.values() for d in x[1]})[-KEEP_FUND:]
    out = [[c, *x[0], [x[1].get(d, 0) for d in dates]] for c, x in sorted(f.items()) if any(d in x[1] for d in dates)]
    write('offshore.js', 'window.OFFSHORE', {'dates': dates, 'f': out})
    return len(out)

# ---------- 境外基金配息（集保結算所 11642，近半年）：{代碼: [頻率, 最近一次每單位配息, 除息日, 本金占比%, 近六次平均, 次數]} ----------
def dividends():
    by = {}
    for r in json.loads(get('https://openapi.tdcc.com.tw/v1/opendata/3-5')):
        r = {k.strip('\ufeff'): str(v or '').strip() for k, v in r.items()}; v = num(r['單位數'])
        if v and v > 0 and r['基金代碼'] and len(r['除息日']) == 8: by.setdefault(r['基金代碼'], []).append((day(r['除息日']), v, num(r['本金/配息']), r['配息頻率']))
    out = {}
    for c, a in sorted(by.items()):
        a = sorted(set(a), key=lambda x: x[0])[-6:]; z = a[-1]
        out[c] = [z[3], z[1], z[0], z[2], round(sum(x[1] for x in a) / len(a), 6), len(a)]
    if len(out) < 100: raise RuntimeError('配息資料太少，保留舊資料')
    write('div.js', 'window.DIV', out)
    return len(out)

# ---------- 個股體檢：{代號: [產業, 本益比, 殖利率%, 淨值比, 累計EPS, 營益率%, 淨利率%, 月營收(億), 月增%, 年增%, 累計年增%, 融資張, 前日融資張, 融券張, 最近股利期別, 最近現金股利]} ----------
TW, TP = 'https://openapi.twse.com.tw/v1/', 'https://www.tpex.org.tw/openapi/v1/'
def rows(url): return json.loads(get(url))
def two(x): return None if x is None else round(x, 2)

def fundamentals():
    old = read('base.js', {}); prev = old.get('s', {}); out = {}; info = {k: old.get(k) for k in ('d', 'q', 'ym')}; bad = 0
    def put(code, i, *vals):
        if CODE.match(code): out.setdefault(code, [None] * 16)[i:i + len(vals)] = vals
    def ratio(a, b): return round(a / b * 100, 1) if a is not None and b else None
    def pe_l():
        for r in rows(TW + 'exchangeReport/BWIBBU_ALL'): put(r['Code'], 1, num(r['PEratio']) or None, num(r['DividendYield']), num(r['PBratio']) or None); info['d'] = day(r['Date'])
    def pe_o():
        for r in rows(TP + 'tpex_mainboard_peratio_analysis'): put(r['SecuritiesCompanyCode'], 1, num(r['PriceEarningRatio']) or None, num(r['YieldRatio']), num(r['PriceBookRatio']) or None)
    def eps(url):
        for r in rows(url):
            c = r.get('公司代號') or r['SecuritiesCompanyCode']; rev, op, net = num(r['營業收入']), num(r['營業利益']), num(r['稅後淨利'])
            put(c, 0, r['產業別']); put(c, 4, num(r.get('基本每股盈餘(元)', r.get('基本每股盈餘'))), ratio(op, rev), ratio(net, rev)); info['q'] = f"{int(r.get('年度') or r['Year']) + 1911} 年前 {r['季別']} 季"
    def rev(url):
        for r in rows(url):
            put(r['公司代號'], 0, r['產業別']); put(r['公司代號'], 7, two((num(r['營業收入-當月營收']) or 0) / 1e5), two(num(r['營業收入-上月比較增減(%)'])), two(num(r['營業收入-去年同月增減(%)'])), two(num(r['累計營業收入-前期比較增減(%)'])))
            info['ym'] = f"{int(r['資料年月'][:-2]) + 1911}-{r['資料年月'][-2:]}"
    def mg_l():
        for r in rows(TW + 'exchangeReport/MI_MARGN'): put(r['股票代號'], 11, num(r['融資今日餘額']) or 0, num(r['融資前日餘額']) or 0, num(r['融券今日餘額']) or 0)
    def mg_o():
        for r in rows(TP + 'tpex_mainboard_margin_balance'): put(r['SecuritiesCompanyCode'], 11, num(r['MarginPurchaseBalance']) or 0, num(r['MarginPurchaseBalancePreviousDay']) or 0, num(r['ShortSaleBalance']) or 0)
    def dv():
        best = {}
        for r in rows(TW + 'opendata/t187ap45_L'):
            when = str(r.get('董事會（擬議）股利分派日') or ''); cash = sum(num(v) or 0 for k, v in r.items() if k.startswith('股東配發') and '(元/股)' in k and '配股' not in k)
            if when > best.get(r['公司代號'], ('',))[0]: best[r['公司代號']] = (when, f"{int(r['股利年度']) + 1911} {r['股利所屬年(季)度']}", round(cash, 4))
        for c, (_, label, cash) in best.items(): put(c, 14, label, cash)
    n = 0
    for name, job, idx, keep in (('本益比-上市', pe_l, (1, 2, 3), 'TWSE'), ('本益比-上櫃', pe_o, (1, 2, 3), 'TPEX'), ('EPS-上市', lambda: eps(TW + 'opendata/t187ap14_L'), (0, 4, 5, 6), 'TWSE'), ('EPS-上櫃', lambda: eps(TP + 'mopsfin_t187ap14_O'), (0, 4, 5, 6), 'TPEX'),
                           ('營收-上市', lambda: rev(TW + 'opendata/t187ap05_L'), (0, 7, 8, 9, 10), 'TWSE'), ('營收-上櫃', lambda: rev(TP + 'mopsfin_t187ap05_O'), (0, 7, 8, 9, 10), 'TPEX'), ('融資券-上市', mg_l, (11, 12, 13), 'TWSE'), ('融資券-上櫃', mg_o, (11, 12, 13), 'TPEX'), ('股利-上市', dv, (14, 15), 'TWSE')):
        try: job(); n += 1
        except Exception as e:
            print('  ', name, '失敗，保留舊資料：', e)
            for c, a in prev.items():                      # 這個來源沒讀到，就沿用上次的欄位
                for i in idx:
                    if out.setdefault(c, [None] * 16)[i] is None: out[c][i] = a[i]
    if not n: raise RuntimeError('全部來源失敗')
    write('base.js', 'window.BASE', {**info, 's': {c: a for c, a in sorted(out.items()) if any(x is not None for x in a[:11])}, 'm': {c: a[11:14] for c, a in out.items() if not any(x is not None for x in a[:11]) and (a[11] or a[13])}})
    return len(out)

# ---------- 除權息、休市日、風險註記、大盤成交值 ----------
def events():
    old = read('ex.js', {}); out = dict(old); n = 0; today = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=8)).date().isoformat()
    def ex():
        a = [[day(r['Date']), r['Code'], r['Name'], r['Exdividend'], num(r['CashDividend']) or None] for r in rows(TW + 'exchangeReport/TWT48U_ALL')]
        a += [[day(r['ExRrightsExDividendDate']), r['SecuritiesCompanyCode'], r['CompanyName'], r['ExRrightsExDividend'].replace('除', ''), num(r['CashDividend']) or None] for r in rows(TP + 'tpex_exright_prepost')]
        out['x'] = sorted(x for x in a if x[0] >= today)
    def hol(): out['h'] = [[day(r['Date']), r['Name'].strip()] for r in rows(TW + 'holidaySchedule/holidaySchedule') if not re.search('開始交易|最後交易', r['Name'])]
    def risk():
        k = {}
        for r in rows(TW + 'announcement/notice') + rows(TP + 'tpex_trading_warning_information'):
            c = r.get('Code') or r.get('SecuritiesCompanyCode')
            if c: k[c] = ['注意', re.sub(r'\s+', ' ', r.get('TradingInfoForAttention') or r.get('TradingInformation') or '')[:160]]
        for r in rows(TW + 'exchangeReport/TWT85U'): k[r['Code']] = ['變更交易', '須先收足款券，流動性較低']
        for r in rows(TW + 'announcement/punish') + rows(TP + 'tpex_disposal_information'):
            c = r.get('Code') or r.get('SecuritiesCompanyCode'); ds = re.findall(r'\d{3}/?\d{2}/?\d{2}', r.get('DispositionPeriod') or '')
            if c and ds and day(ds[-1]) >= today: k[c] = ['處置', f'{day(ds[0])} 到 {day(ds[-1])}，分盤撮合，可能要先收款券']
        out['r'] = k
    def turn():
        t = dict(map(tuple, old.get('t', []))); t.update({day(r['Date']): round(num(r['TradeValue']) / 1e8) for r in rows(TW + 'exchangeReport/FMTQIK')}); out['t'] = [list(x) for x in sorted(t.items())[-120:]]
    for name, job in (('除權息', ex), ('休市日', hol), ('注意處置', risk), ('成交值', turn)):
        try: job(); n += 1
        except Exception as e: print('  ', name, '失敗，保留舊資料：', e)
    if not n: raise RuntimeError('全部來源失敗')
    write('ex.js', 'window.EXD', out)
    return len(out.get('x', []))

# ---------- 利率與通膨：美國財政部、紐約聯準銀行、美國勞工統計局、中央銀行 ----------
def rates():
    out = read('rate.js', {}); n = 0; year = dt.date.today().year
    def ust():
        a = []
        for y in (year - 1, year): a += list(csv.DictReader(io.StringIO(get(f'https://home.treasury.gov/resource-center/data-chart-center/interest-rates/daily-treasury-rates.csv/{y}/all?type=daily_treasury_yield_curve&field_tdr_date_value={y}&page&_format=csv'))))
        cols = [('1 Mo', '1 月'), ('3 Mo', '3 月'), ('6 Mo', '6 月'), ('1 Yr', '1 年'), ('2 Yr', '2 年'), ('3 Yr', '3 年'), ('5 Yr', '5 年'), ('7 Yr', '7 年'), ('10 Yr', '10 年'), ('20 Yr', '20 年'), ('30 Yr', '30 年')]
        a = sorted((dt.datetime.strptime(r['Date'], '%m/%d/%Y').date().isoformat(), [num(r.get(c)) for c, _ in cols]) for r in a)
        if len(a) < 2: raise RuntimeError('沒有殖利率資料')
        ago = lambda d: [x for x in a if x[0] <= (dt.date.fromisoformat(a[-1][0]) - dt.timedelta(days=d)).isoformat()]
        out['ust'] = {'k': [t for _, t in cols], 'v': [list(x) for x in (a[-1], (ago(30) or a)[-1], (ago(365) or a)[-1 if ago(365) else 0])], 'p': a[-2][1]}
    def fed():
        r = json.loads(get('https://markets.newyorkfed.org/api/rates/unsecured/effr/last/1.json'))['refRates'][0]; out['fed'] = [r['effectiveDate'], r['targetRateFrom'], r['targetRateTo'], r['percentRate']]
    def bls(key, sid):
        d = [(f"{x['year']}-{x['period'][1:]}", num(x['value'])) for x in json.loads(get('https://api.bls.gov/publicAPI/v1/timeseries/data/' + sid))['Results']['series'][0]['data'] if x['period'] != 'M13' and num(x['value'])]
        d.sort(); m = dict(d); z = d[-1]
        if key == 'job': out['job'] = list(z); return
        b = m.get(f'{int(z[0][:4]) - 1}{z[0][4:]}')
        if not b: raise RuntimeError('缺去年同月')
        out['cpi'] = [z[0], round((z[1] / b - 1) * 100, 1)]
    def cbc():
        t = re.sub(r'<[^>]+>', ' ', get('https://www.cbc.gov.tw/tw/lp-370-1.html')); r = re.search(r'(20\d\d)/(\d{1,2})/(\d{1,2})\s+(\d\.\d+)\s+(\d\.\d+|\d)\s', t); out['cbc'] = [f'{r[1]}-{int(r[2]):02d}-{int(r[3]):02d}', float(r[4])]
    for name, job in (('美債殖利率', ust), ('聯邦基金利率', fed), ('美國 CPI', lambda: bls('cpi', 'CUUR0000SA0')), ('美國失業率', lambda: bls('job', 'LNS14000000')), ('重貼現率', cbc)):
        try: job(); n += 1
        except Exception as e: print('  ', name, '失敗，保留舊資料：', e)
    if not n: raise RuntimeError('全部來源失敗')
    write('rate.js', 'window.RATE', out)
    return n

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

# ---------- 巨鯨：華爾街機構 13F（美國 SEC EDGAR，每季） ----------
FUNDS_13F = [('berkshire', 1067983), ('bridgewater', 1350694), ('renaissance', 1037389), ('citadel', 1423053), ('point72', 1603466), ('soros', 1029160),
             ('duquesne', 1536411), ('appaloosa', 1656456), ('tiger', 1167483), ('thirdpoint', 1040273), ('ark', 1697748), ('baupost', 1061768), ('norges', 1374170)]
SEC_CONTACT = os.environ.get('SEC_CONTACT', '').strip()   # 證管會要求自動程式附聯絡信箱；存在 GitHub Secrets，不公開

def sec(url):
    time.sleep(0.4)                              # SEC 上限為每秒 10 次，這裡放慢很多
    return get(url, tries=2, ua='Finance1 ' + SEC_CONTACT)

FUND_NAME = re.compile(r'\b(TR|TRUST|FDS?|FUNDS?|ETF)\b(?!.*\bETF\b)', re.I)

def parse_13f(xml):
    """回傳 {(CUSIP, 選擇權類別): [公司, 市值(美元), 股數]}"""
    out = {}
    for t in ET.fromstring(xml).iter():
        if t.tag.split('}')[-1] != 'infoTable': continue
        f = {e.tag.split('}')[-1]: (e.text or '').strip() for e in t.iter()}
        r = out.setdefault((f['cusip'].upper(), f.get('putCall', '').upper()), [f['nameOfIssuer'] + (' ' + f['titleOfClass'] if FUND_NAME.search(f['nameOfIssuer']) else ''), 0, 0])
        r[1] += num(f['value']) or 0; r[2] += num(f['sshPrnamt']) or 0
    price = sorted(v[1] / v[2] for k, v in out.items() if v[2] and not k[1])
    if price and price[len(price) // 2] < 1.5:      # 少數機構以「千美元」填報，換回美元
        for v in out.values(): v[1] *= 1000
    return out

def filing(cik, acc):
    base = f'https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace("-", "")}/'
    items = json.loads(sec(base + 'index.json'))['directory']['item']
    names = [i['name'] for i in items if i['name'].lower().endswith('.xml') and i['name'] != 'primary_doc.xml']
    return parse_13f(sec(base + names[0]))

def summarize(new, old):
    stock = {k[0]: v for k, v in new.items() if not k[1]}; prev = {k[0]: v for k, v in old.items() if not k[1]}
    rank = sorted(stock.items(), key=lambda x: -x[1][1])
    for c, v in stock.items():                  # 股票分割：股數變整數倍、股價反向變動時，還原上季股數再比較
        o = prev.get(c)
        if not o or not o[2] or not v[2] or not o[1] or not v[1]: continue
        k = v[2] / o[2]; r = round(k) if k > 1 else 1 / round(1 / k)
        if r != 1 and abs(k / r - 1) < .02 and abs(k * (v[1] / v[2]) / (o[1] / o[2]) - 1) < .25: prev[c] = [o[0], o[1], o[2] * r]
    move = [[v[0], round((v[2] - prev[c][2]) / v[2] * v[1]) if c in prev else round(v[1]), round((v[2] / prev[c][2] - 1) * 100, 1) if c in prev and prev[c][2] else None, '' if c in prev else '新增'] for c, v in stock.items() if v[2]]
    move = sorted(move + [[v[0], -round(v[1]), -100, '出清'] for c, v in prev.items() if c not in stock], key=lambda x: -x[1])
    return {'total': round(sum(v[1] for v in stock.values())), 'up': [m for m in move[:5] if m[1] > 0], 'dn': [m for m in move[::-1][:5] if m[1] < 0], 'opt': round(sum(v[1] for k, v in new.items() if k[1])), 'n': len(stock),
            'top': [[v[0], round(v[1]), round(v[2]), round(prev[c][2]) if c in prev else None] for c, v in rank[:20]],
            'new': [[v[0], round(v[1])] for c, v in rank if c not in prev][:6],
            'out': [[v[0], round(v[1])] for c, v in sorted(prev.items(), key=lambda x: -x[1][1]) if c not in stock][:6]}

def institutions():
    if not SEC_CONTACT: raise RuntimeError('尚未設定 SEC_CONTACT 聯絡信箱，略過')
    old, out, bad, good, end = read('inst.js', {}), {}, 0, 0, time.time() + 300
    for key, cik in FUNDS_13F:
        try:
            if time.time() > end or (bad >= 3 and not good): raise RuntimeError('略過，保留舊資料')
            r = json.loads(sec(f'https://data.sec.gov/submissions/CIK{cik:010d}.json'))['filings']['recent']
            q = {}
            for form, rep, filed, acc in zip(r['form'], r['reportDate'], r['filingDate'], r['accessionNumber']):
                if form == '13F-HR': q.setdefault(rep, (filed, acc))
            qs = sorted(q.items(), reverse=True)[:4]
            for i, (d1, (f1, a1)) in enumerate(qs[:-1]):
                if old.get(key, {}).get('acc') == a1 and old[key].get('v') == 4: out[key] = old[key]; break
                new = filing(cik, a1)
                if len(new) < 5: continue                # 申請保密的季度只有空表，改看前一季
                d0, (f0, a0) = qs[i + 1]; prev = filing(cik, a0)
                if len(prev) < 5: d0, prev = None, new   # 前一季也保密，不比較增減
                out[key] = {'v': 4, 'acc': a1, 'cik': cik, 'q': d1, 'pq': d0, 'filed': f1, 'hold': i, **summarize(new, prev)}; break
            else: raise RuntimeError('近幾季都沒有公開明細')
            good += 1
        except Exception as e:
            bad += 1; print('  ', key, '失敗', e, re.sub(r'<[^>]+>|\s+', ' ', e.read().decode('utf-8', 'ignore'))[:400] if hasattr(e, 'read') else '', flush=True)
            if key in old: out[key] = old[key]
    if not out: raise RuntimeError('沒有取得任何機構資料')
    write('inst.js', 'window.INST', out)
    return len(out) - bad

# ---------- 巨鯨：台股大戶（集保戶股權分散表 11452，每週） ----------
def holders(text=None):
    old = read('holders.js', {'dates': [], 'h': {}})
    rows = json.loads(text or get('https://openapi.tdcc.com.tw/v1/opendata/1-5'))
    val = lambda r, name: next(v for k, v in r.items() if k.strip('\ufeff') == name)
    d = day(val(rows[0], '資料日期'))
    if d in old['dates']: return len(old['h'])
    cur = {}
    for r in rows:
        code, lv = val(r, '證券代號').strip(), int(val(r, '持股分級'))
        if not CODE.match(code) or not 12 <= lv <= 15: continue
        x = cur.setdefault(code, [0, 0, 0]); p = num(val(r, '占集保庫存數比例%')) or 0
        x[2] = round(x[2] + p, 2)                # 400 張以上合計
        if lv == 15: x[0], x[1] = p, int(num(val(r, '人數')) or 0)
    dates = (old['dates'] + [d])[-26:]; cut = len(old['dates']) + 1 - len(dates)
    h = {c: ((old['h'].get(c) or [None] * len(old['dates'])) + [cur.get(c)])[cut:] for c in sorted(set(old['h']) | set(cur))}
    write('holders.js', 'window.HOLDERS', {'dates': dates, 'h': {c: v for c, v in h.items() if any(v)}})
    return len(cur)

# ---------- 巨鯨：加密貨幣（Hyperliquid 公開帳戶；部位由網頁即時讀取） ----------
def whales():
    rows = json.loads(get('https://stats-data.hyperliquid.xyz/Mainnet/leaderboard'))['leaderboardRows']
    live = [r for r in rows if float(dict(r['windowPerformances'])['month']['vlm']) > 0]
    size, end = {}, time.time() + 180
    for r in sorted(live, key=lambda r: -float(r['accountValue']))[:160]:   # 本月有交易、資產最大的 160 個帳戶
        if time.time() > end: break
        try: st = json.loads(get('https://api.hyperliquid.xyz/info', tries=1, data={'type': 'clearinghouseState', 'user': r['ethAddress']}))
        except Exception: continue
        time.sleep(0.12)
        size[r['ethAddress']] = float(st['marginSummary']['totalNtlPos'])
    out = [u for u in sorted(size, key=size.get, reverse=True) if size[u] >= 1e6][:40]
    if len(out) < 5: raise RuntimeError('大戶名單太少，保留舊資料')
    write('whales.js', 'window.WHALES', out)
    return len(out)

def main():
    failed, rows = 0, []
    for name, job in (('上市股票', twse), ('上櫃股票', tpex), ('加權指數', taiex)):
        try: got = job(); rows += got; print(name, len(got), '筆')
        except Exception as e: failed += 1; print(name, '失敗：', e)
    if rows: print('股票共', merge_prices(rows), '檔')
    for name, job in (('基金', lambda: merge_funds([get('https://www.sitca.org.tw/MemberK0000/F/03/nav.csv')])), ('境外基金', offshore), ('境外配息', dividends), ('個股體檢', fundamentals), ('除權息與註記', events), ('利率通膨', rates), ('新聞', news), ('機構 13F', institutions), ('台股大戶', holders), ('加密巨鯨', whales)):
        try: print(name, job(), '筆')
        except Exception as e: failed += 1; print(name, '失敗：', e)
    write('meta.js', 'window.META', {'at': dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')})
    sys.exit(1 if failed == 13 else 0)

if __name__ == '__main__': main()
