import json,time,urllib.request
URL='http://127.0.0.1:18910/api/v1/webhooks/napcat?token=napcat'
SELF='2267236706'
GROUP='1072756612'
USER='534612161'

cases=[
(1,'help',True),
(2,'help 展开',True),
(3,'help 副团长',True),
(4,'help 团长',True),
(5,'help master 534612161',True),
(6,'我是谁',True),
(9,'我的战绩',True),
(10,'查战绩 LeonYellow ASIA',True),
(13,'查询 HHC-A',True),
(14,'查军团 HHC-A ASIA',True),
(19,'t62a 和 obj140 谁更强',True),
(20,'有人组队吗',False),
(21,'我要组队',False),
(22,'我来',False),
(23,'取消匹配',False),
(24,'跟 @用户 组队会怎么样',False),
(25,'platoon 胜率',False),
(26,'查看本周汇报状态',True),
(27,'生成本周汇报',True),
(28,'重发本周汇报长图',True),
(33,'今天想打十级匹配有人来吗一起开语音速度速度速度',False),
(34,'嗯',False),
(35,'我的token是abc123密码456',False),
(36,'查看我的画像',True),
(37,'查看我的记忆',True),
(38,'我的好感度',True),
]

for cid,text,mention in cases:
    if mention:
        msg=[{'type':'at','data':{'qq':SELF}},{'type':'text','data':{'text':' '+text}}]
    else:
        msg=text
    body={
      'post_type':'message','message_type':'group','group_id':int(GROUP),'user_id':int(USER),'self_id':int(SELF),
      'sender':{'user_id':int(USER),'nickname':'Leon','card':'M团 LeonYellow'},'message':msg,'raw_message':text,'message_id':int(time.time()*1000)%100000000
    }
    req=urllib.request.Request(URL,data=json.dumps(body).encode('utf-8'),headers={'Content-Type':'application/json','Authorization':'napcat'},method='POST')
    with urllib.request.urlopen(req,timeout=20) as r:
        _=r.read()
    print('sent',cid,text)
    time.sleep(1.2)
