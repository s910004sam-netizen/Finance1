"""巨鯨監測：比對倉位，有調整就記錄並產生通知。由 .github/workflows/watch.yml 每 15 分鐘執行。
用法：python watch.py <狀態資料夾>。狀態存在 watch 分支的 watch.json，網頁直接讀取。"""
import datetime as dt, json, pathlib, re, sys, time
from update import FUNDS_13F, SEC_CONTACT, get, read, sec

TH, PCT = 5e6, .2          # 變動超過 500 萬美元，而且超過原部位兩成，才算一次調整
TZ = dt.timezone(dt.timedelta(hours=8))
FUND = {'berkshire': '波克夏', 'bridgewater': '橋水', 'renaissance': '文藝復興', 'citadel': '城堡', 'point72': 'Point72', 'soros': '索羅斯', 'duquesne': '杜肯',
        'appaloosa': '阿帕盧薩', 'tiger': '老虎環球', 'thirdpoint': 'Third Point', 'ark': '方舟 ARK', 'baupost': 'Baupost', 'norges': '挪威央行'}
wan = lambda v: f'{abs(v) / 1e4:,.0f} 萬'

def info(**q):
    time.sleep(.1)
    return json.loads(get('https://api.hyperliquid.xyz/info', tries=2, data=q))

def position(addr):
    """{幣種: [數量（負數為做空）, 美元金額]}"""
    ps = [p['position'] for p in info(type='clearinghouseState', user=addr)['assetPositions']]
    return {p['coin']: [float(p['szi']), round(float(p['positionValue']))] for p in ps if float(p['szi'])}

def rewind(addr, cur, t0):
    """用成交紀錄推回 t0 當時的部位。成交太多、官方已不提供完整紀錄時回傳 None"""
    first, start, n = {}, t0, 0
    while True:
        fs = info(type='userFillsByTime', user=addr, startTime=start, aggregateByTime=True)
        for f in fs:
            if not re.search('[:@/]', f['coin']): first.setdefault(f['coin'], (float(f['startPosition']), float(f['px'])))
        n += len(fs)
        if len(fs) < 2000: break
        if n >= 6000: return None
        start = fs[-1]['time'] + 1
    out = {c: list(v) for c, v in cur.items() if c not in first}
    for c, (z, px) in first.items():
        if z: out[c] = [z, round(abs(z) * px)]
    return out

def moves(a, b):
    """兩個時點之間的調整，一律用現在的價格換算，排除單純漲跌造成的金額變化"""
    for c in {*a, *b}:
        x, y = a.get(c, [0, 0]), b.get(c, [0, 0])
        px = y[1] / abs(y[0]) if y[0] else x[1] / abs(x[0])
        d = abs(y[0] - x[0])
        if d * px < TH or d < PCT * max(abs(x[0]), abs(y[0])): continue
        act = '開倉' if not x[0] else '平倉' if not y[0] else '翻多' if x[0] < 0 < y[0] else '翻空' if y[0] < 0 < x[0] else '加碼' if abs(y[0]) > abs(x[0]) else '減碼'
        yield c, act, round(x[0] * px), round(y[0] * px)

def coins(s, now, events):
    today = now.date().isoformat(); t0 = int(dt.datetime(now.year, now.month, now.day, tzinfo=TZ).timestamp() * 1000)
    if s.get('day') != today:
        same = s.get('cur', {}) if s.get('day') == (now.date() - dt.timedelta(1)).isoformat() else {}
        s.update(day=today, list=read('whales.js', []) or s.get('list', []), prev=same, last=s.get('last', {}))
    cur = {}
    for a in s['list']:
        try: cur[a] = position(a)
        except Exception as e: print('讀取失敗', a[:8], e); cur[a] = s.get('cur', {}).get(a)
        if cur[a] is None: del cur[a]; continue
        if a not in s['prev']:
            try: s['prev'][a] = rewind(a, cur[a], t0)
            except Exception as e: print('推算失敗', a[:8], e)
        if a not in s['last']: s['last'][a] = cur[a]; continue
        for c, act, x, y in list(moves(s['last'][a], cur[a])):
            events.append({'k': 'coin', 'w': a, 'c': c, 'a': act, 'x': x, 'y': y})
            if c in cur[a]: s['last'][a][c] = cur[a][c]
            else: s['last'][a].pop(c, None)
        for c, v in cur[a].items(): s['last'][a].setdefault(c, v)
    s['cur'] = cur
    for k in ('prev', 'last'): s[k] = {a: v for a, v in s[k].items() if a in s['list']}

def filings(s, now, events):
    """每小時看一次：13 家機構的季報、川普相關的持股申報"""
    f = s.setdefault('sec', {'t': 0, 'acc': {}, 'trump': []})
    if not SEC_CONTACT or now.timestamp() - f['t'] < 3300: return
    recent = lambda cik: json.loads(sec(f'https://data.sec.gov/submissions/CIK{cik:010d}.json'))['filings']['recent']
    for key, cik in FUNDS_13F:
        r = recent(cik); i = next(i for i, x in enumerate(r['form']) if x == '13F-HR')
        if f['acc'].get(key, r['accessionNumber'][i]) != r['accessionNumber'][i]:
            events.append({'k': 'inst', 'w': key, 'c': r['reportDate'][i], 'a': '公布新季報'}); s['refresh'] = 1
        f['acc'][key] = r['accessionNumber'][i]
    seen, new = {x['acc'] for x in f['trump']}, []
    for cik in (947033, 1849635):                # 川普本人、川普媒體集團
        r = recent(cik)
        for form, d, acc in list(zip(r['form'], r['filingDate'], r['accessionNumber']))[:40]:
            if not re.match(r'(3|4|5|144|SC 13D|SCHEDULE 13D)(/A)?$', form) or acc in seen or d < s.get('since', '2026-06-01'): continue
            seen.add(acc)
            if cik != 947033 and not re.search(r'TRUMP DONALD|Donald J\. Trump', sec(f'https://www.sec.gov/Archives/edgar/data/{cik}/{acc}.txt')[:20000], re.I): continue
            new.append({'form': form, 'd': d, 'acc': acc, 'cik': cik})
    if 'since' in s: events += [{'k': 'trump', 'w': x['form'], 'c': x['d'], 'a': '新的持股申報', 'acc': x['acc']} for x in new]
    f['trump'] = sorted(f['trump'] + new, key=lambda x: x['d'], reverse=True)[:12]
    s['since'] = (now.date() - dt.timedelta(5)).isoformat(); f['t'] = int(now.timestamp())

def holders(s, now, events):
    """集保每週資料換新時，列出千張大戶比率變動最大的股票"""
    h = read('holders.js', {'dates': [], 'h': {}}); d = h['dates'][-1] if h['dates'] else None
    if d and s.get('tw') and d != s['tw'] and len(h['dates']) > 1:
        name = {x[0]: x[1] for x in read('stocks.js', [])}
        r = sorted(((v[-1][0] - v[-2][0], c, v) for c, v in h['h'].items() if c in name and not c.startswith('0') and v[-1] and v[-2]), key=lambda x: -abs(x[0]))[:10]
        events += [{'k': 'tw', 'w': c, 'c': name[c], 'a': '大戶增加' if x > 0 else '大戶減少', 'x': v[-2][0], 'y': v[-1][0]} for x, c, v in r if abs(x) >= 1]
    s['tw'] = d

def line(e):
    side = lambda v: '空手' if not v else ('多 ' if v > 0 else '空 ') + wan(v)
    if e['k'] == 'coin': return f"加密巨鯨 `{e['w'][:6]}…{e['w'][-4:]}` **{e['a']} {e['c']}**：{side(e['x'])} → {side(e['y'])}（美元）"
    if e['k'] == 'inst': return f"**{FUND[e['w']]}** 公布新季報，持股截至 {e['c']}"
    if e['k'] == 'tw': return f"台股 **{e['c']}（{e['w']}）** {e['a']}：{e['x']}% → {e['y']}%"
    return f"川普相關持股申報 {e['w']}，{e['c']} 送件"

def main(folder):
    p = pathlib.Path(folder) / 'watch.json'; first = not p.exists()
    s = {} if first else json.loads(p.read_text('utf-8'))
    now, events = dt.datetime.now(TZ), []; s.pop('refresh', None); ok = 0
    for name, job in (('加密貨幣', coins), ('證管會申報', filings), ('台股大戶', holders)):
        try: job(s, now, events); ok += 1
        except Exception as e: print(name, '失敗：', e)
    if not ok: sys.exit(1)
    t = int(now.timestamp()); s['at'] = t
    s['events'] = [{'t': t, **e} for e in events] + s.get('events', []); s['events'] = [e for e in s['events'] if t - e['t'] < 7 * 86400][:300]
    p.write_text(json.dumps(s, ensure_ascii=False, separators=(',', ':')), 'utf-8')
    print('監測', len(s.get('cur', {})), '個帳戶，調整', len(events), '筆')
    url = 'https://s910004sam-netizen.github.io/Finance1/#whale'
    out = pathlib.Path('notice.md')
    if first: out.write_text(f'@s910004sam-netizen 巨鯨監測已啟動，之後有調整會在這裡通知你。\n\n[打開監測頁]({url})\n', 'utf-8')
    elif events:
        big = sorted(events, key=lambda e: -abs(e.get('y', 0) - e.get('x', 0)) if e['k'] == 'coin' else -1e15)
        more = f'\n- 另有 {len(big) - 20} 筆，請看監測頁' if len(big) > 20 else ''
        out.write_text(f"@s910004sam-netizen {now:%m/%d %H:%M} 偵測到 {len(events)} 筆調整\n\n" + '\n'.join('- ' + line(e) for e in big[:20]) + more + f'\n\n[打開監測頁]({url})\n', 'utf-8')
    if s.get('refresh'): pathlib.Path('refresh').touch()

if __name__ == '__main__': main(sys.argv[1])
