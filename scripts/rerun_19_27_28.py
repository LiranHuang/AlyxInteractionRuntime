import json,time,urllib.request
URL='http://127.0.0.1:18910/api/v1/webhooks/snowluma?token=snowluma'
SELF='2267236706'; GROUP='1072756612'; USER='534612161'

def send(text,mention):
    msg=[{'type':'at','data':{'qq':SELF}},{'type':'text','data':{'text':' '+text}}] if mention else text
    body={'post_type':'message','message_type':'group','group_id':int(GROUP),'user_id':int(USER),'self_id':int(SELF),
    'sender':{'user_id':int(USER),'nickname':'Leon','card':'M团 LeonYellow'},'message':msg,'raw_message':text,'message_id':int(time.time()*1000)%100000000}
    req=urllib.request.Request(URL,data=json.dumps(body).encode('utf-8'),headers={'Content-Type':'application/json','Authorization':'snowluma'},method='POST')
    with urllib.request.urlopen(req,timeout=20) as r: r.read()
    print('sent',text)

# test19-1
send('t62a 和 obj140 谁更强',True); time.sleep(1.2)
# test19-2 create pending then unrelated
send('有人组队吗',False); time.sleep(1.2)
send('t62a 和 obj140 谁更强',True); time.sleep(1.2)
# test19-3 valid mode
send('匹配模式 10级',True); time.sleep(1.2)
# clear
send('取消匹配',False); time.sleep(1.2)
# test19-4 pending then cancel
send('有人组队吗',False); time.sleep(1.2)
send('不用了',True); time.sleep(1.2)
# weekly
send('生成本周汇报',True); time.sleep(1.2)
send('重发本周汇报长图',True); time.sleep(1.2)
