板トレ練習場 yfinance版

■ Windows
1. python.org から Python 3 を入れる（最初だけ）
2. start.bat をダブルクリック。ブラウザが自動で開きます

■ Mac
ターミナルでこのフォルダに移動して、次の2行を実行
  python3 -m pip install --upgrade yfinance
  python3 server.py
（pip が externally-managed と表示して止まる場合）
  python3 -m venv venv
  venv/bin/pip install yfinance
  venv/bin/python server.py

■ 知っておくこと
・株価は実際の1分足で、約20分遅れです。板と歩み値は模擬です。
・取得した1分足は cache.json に貯まり、後からその日を再生できます。
・yfinance は非公式です。急に使えなくなることや、足が欠けることがあります。
  取得できないときは start.bat（または pip の行）で更新してください。
・個人の学習用です。公開・配布・商用の表示には使わないでください。
・実際の売買注文は出ません。
