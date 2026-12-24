# 我的財經總部

## 直接使用
解壓縮後打開 `index.html`。`data` 資料夾要和它放在一起。
這樣用時，台股與基金會停在打包當天，其他區塊會連網更新。

## 讓台股和基金每天自動更新（免費，約 10 分鐘）
1. 到 github.com 註冊並登入，右上角「+」→ New repository，名稱填 `finance`，選 Public，按 Create。
   注意：Public 代表知道網址的人都看得到。
2. 在新頁面點「uploading an existing file」，把 `index.html`、`update.py`、`README.md` 和 `data` 資料夾拖進去，按 Commit changes。
3. 點 Add file → Create new file，檔名輸入 `.github/workflows/update.yml`，把 `排程內容.txt` 的內容全部貼上，按 Commit changes。
4. 點上方 Actions → 左側「每日資料更新」→ Run workflow，等綠色勾勾出現。
5. 點 Settings → Pages，Branch 選 `main`，按 Save。幾分鐘後頁面會顯示你的網址。

之後每天早上和晚上各更新一次。要公開給別人看，請先在網站「設定」了解公開模式：
它只影響你自己的瀏覽器。若要讓所有訪客都不看到媒體 RSS，請把 `index.html` 裡的 `load('open',false)` 改成 `load('open',true)`。

## 資料來源與授權
- 臺灣證券交易所 OpenAPI、證券櫃檯買賣中心 OpenAPI：每日收盤行情
- 金融監督管理委員會證券期貨局：證券投資信託基金每日淨值（資料集 11109）
- 以上依「政府資料開放授權條款第 1 版」利用：https://data.gov.tw/license
- 美國財政部 Fiscal Data、美國聯準會、The GDELT Project (https://www.gdeltproject.org/)
- 初始歷史資料取自以同一授權釋出的每日存檔：88jiayu/tw-chip-open-data、johnsophia-hub/tw-market-opendata-daily、justin2061/fundstar
- 圖表與行事曆元件：TradingView
