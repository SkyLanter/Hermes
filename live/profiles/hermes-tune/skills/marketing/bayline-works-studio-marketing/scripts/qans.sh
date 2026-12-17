#!/bin/bash
# Post one Quora answer through the debug Chrome (CDP).
# usage: CDP_PORT=9333 CDP_DIR=/c/hermes/home/cache/scratch/cdp qans.sh <question-url> <answer.txt>
# answer.txt: plain text, paragraphs separated by blank lines.
export CDP_PORT=${CDP_PORT:-9333}
CDP_DIR=${CDP_DIR:-/c/hermes/home/cache/scratch/cdp}
cd "$CDP_DIR" || exit 2
URL="$1"; TXT="$2"
timeout 70 node cdp.mjs nav "$URL" 10000 >/dev/null 2>&1; sleep 2
P=$(timeout 40 node cdp.mjs eval "(()=>{const e=[...document.querySelectorAll('button,div[role=button],a')].filter(x=>/^Answer/i.test((x.innerText||'').trim())&&x.getBoundingClientRect().width>0&&x.getBoundingClientRect().height>0).pop(); if(!e) return 'none'; const r=e.getBoundingClientRect(); return Math.round(r.x+r.width/2)+' '+Math.round(r.y+r.height/2);})()" 2>&1|tail -1)
echo "btn=$P"
[ "$P" = "none" ] && exit 3
timeout 40 node cdp.mjs click $P >/dev/null 2>&1; sleep 5
python - "$TXT" <<'PY'
import json,sys
t=open(sys.argv[1],encoding='utf-8').read().strip()
js="(()=>{const ed=[...document.querySelectorAll('[contenteditable=true]')].filter(e=>e.getBoundingClientRect().width>0).pop(); if(!ed) return 'noed'; ed.focus(); const parts=%s; for(let i=0;i<parts.length;i++){ if(i) document.execCommand('insertParagraph'); document.execCommand('insertText',false,parts[i]); } return 'len='+ed.textContent.length;})()" % json.dumps([p for p in t.split('\n\n') if p.strip()])
open('_q.js','w',encoding='utf-8').write(js)
PY
timeout 60 node cdp.mjs eval "$(cat _q.js)" 2>&1|tail -1
sleep 1
timeout 40 node cdp.mjs eval "(()=>{const b=[...document.querySelectorAll('button,div[role=button]')].filter(x=>/^Post$/i.test((x.innerText||'').trim())&&x.getBoundingClientRect().width>0).pop(); if(!b) return 'nopostbtn'; b.click(); return 'clicked';})()" 2>&1|tail -1
sleep 4
timeout 40 node cdp.mjs eval "(()=>{const b=[...document.querySelectorAll('button,div[role=button]')].find(x=>x.textContent.trim()==='Done'&&x.getBoundingClientRect().width>0); if(b){b.click(); return 'done';} return 'nodlg';})()" 2>&1|tail -1
sleep 2
timeout 40 node cdp.mjs eval "(()=>{const b=[...document.querySelectorAll('button,div[role=button]')].filter(x=>x.textContent.trim()==='Post'&&x.getBoundingClientRect().width>0).pop(); if(b){b.click(); return 'posted';} return 'nopost';})()" 2>&1|tail -1
sleep 7
timeout 40 node cdp.mjs eval "location.href" 2>&1|tail -1
