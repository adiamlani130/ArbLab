"""Pull Kalshi CS2 match-winner paths (KXCS2GAME) into data/sports_cache/cs2.jsonl with batch candles.
Start detected from trading (pull_sports.detect_start), 2-minute samples. Run: python scripts/pull_cs2.py"""
import sys, json, time
import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pull_sports as ps
ps.RATE = 0.4
mk={}; cur=None
for _ in range(10):
    if ps.get('/markets',series_ticker='KXCS2GAME',status='settled',limit=1).get('markets'): break
    time.sleep(10)
while True:
    r=ps.get('/markets',series_ticker='KXCS2GAME',status='settled',limit=1000,cursor=cur)
    for m in r.get('markets',[]): mk.setdefault(m['event_ticker'],[]).append(m)
    cur=r.get('cursor')
    if not cur or not r.get('markets'): break
ev=[]
for e,ms in mk.items():
    ms=[m for m in ms if m.get('result') in ('yes','no')]
    if len(ms)!=2 or sum(m['result']=='yes' for m in ms)!=1: continue
    ms=sorted(ms,key=lambda m:m['ticker']); A,B=ms
    close=min(ps.ts(m['close_time']) for m in ms)
    occ=ps.ts(A.get('occurrence_datetime') or A.get('expected_expiration_time'))
    ev.append(dict(ev=e,A=A,B=B,close=close,sched=occ-120*60 if occ else None))
ps.log('events',len(ev))
out=open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'data', 'sports_cache', 'cs2.jsonl'),'w')
W=6*3600
for i in range(0,len(ev),30):
    chunk=ev[i:i+30]
    a=min(x['close']-W for x in chunk); b=max(x['close'] for x in chunk)+120
    # one call per chunk if it fits, else per event
    groups=[chunk] if (b-a)//60*len(chunk)<=10000 else [[x] for x in chunk]
    for g in groups:
        a=min(x['close']-W for x in g); b=max(x['close'] for x in g)+120
        r=ps.get('/markets/candlesticks',market_tickers=",".join(x['A']['ticker'] for x in g),start_ts=a,end_ts=b,period_interval=1)
        cs={m['market_ticker']:m.get('candlesticks',[]) for m in r.get('markets',[])}
        for x in g:
            c=[k for k in cs.get(x['A']['ticker'],[]) if x['close']-W<=k['end_period_ts']<=x['close']+120]
            if not c or not x['sched']: continue
            st=ps.detect_start(c,x['close'],min(x['sched'],x['close']-3*3600),moves=5)
            if st is None: continue
            n=max(2,min(300,int((x['close']-st)/60/2)+1))
            pre=list(ps.last_before(c,st+60))
            bb,aa=ps.series_at(c,st,2,n)
            if pre[1] is None or aa.count(None)>n/2: continue
            out.write(json.dumps(dict(ev=x['ev'],start=st,sched=x['sched'],A=x['A'].get('yes_sub_title'),B=x['B'].get('yes_sub_title'),
                won=x['A']['result']=='yes',pre=pre,b=bb,a=aa))+"\n")
    out.flush(); ps.log(i)
ps.log('done')
