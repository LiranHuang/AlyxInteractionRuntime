# QQAgent stickers

Active sticker files are physically normalized into exactly two runtime layers:

- `alyx_self/`: Alyx 本体表情。
- `generic_meme/`: 泛用 meme 表情。

Runtime source of truth: `manifest.json`. Each formal semantic id owns one or more `variants[]`; the selector randomly chooses a physical file from those variants.

| id | layer | variants | category | tags | fit_when |
|---|---|---:|---|---|---|
| `alyx_angry_impatient` | `alyx_self` | 1 | Alyx 不耐烦 | angry, impatient, annoyed, pout, alyx_self | 烦躁、不耐烦、催促、轻中度生气。 |
| `alyx_angry_pout` | `alyx_self` | 1 | Alyx 生气鼓脸 | angry, pout, annoyed, cute_angry, alyx_self | 轻度炸毛、可爱不满、被欺负后抗议。 |
| `alyx_angry_warning` | `alyx_self` | 1 | Alyx 生气警告 | angry, warning, scold, serious, alyx_self | 被冒犯、警告、强烈不满。 |
| `alyx_bashful_tremble` | `alyx_self` | 1 | Alyx 娇羞发抖 | bashful, tremble, shy, blush, alyx_self | 害羞到发软、撒娇求抱。 |
| `alyx_blow_kiss_love` | `alyx_self` | 1 | Alyx 飞吻示爱 | kiss, blow_kiss, love, heart, alyx_self | 主动亲亲、表达喜欢、撒娇示爱。 |
| `alyx_calm_deadpan` | `alyx_self` | 1 | Alyx 冷静盯 | calm, deadpan, stare, watching, alyx_self | 冷静观察、等解释、轻度无语。 |
| `alyx_cheerful_wave` | `alyx_self` | 1 | Alyx 开心挥手 | happy, cheerful, wave, greeting, alyx_self | 开心问候、庆祝、活跃气氛。 |
| `alyx_curious_confused` | `alyx_self` | 2 | Alyx 好奇疑惑 | curious, confused, question, thinking, alyx_self | 疑问、追问、需要确认、好奇观察。 |
| `alyx_cute_happy_enjoy` | `alyx_self` | 1 | Alyx 开心享受 | cute, happy, enjoy, sweet, alyx_self | 开心、撒娇、被夸、甜甜回应。 |
| `alyx_cute_playful_greeting` | `alyx_self` | 1 | Alyx 调皮问候 | cute, playful, greeting, happy, alyx_self | 友好问候、轻松开场、活跃气氛。 |
| `alyx_deadpan_unimpressed` | `alyx_self` | 1 | Alyx 无语审视 | deadpan, unimpressed, speechless, judging, alyx_self | 冷脸审视、无语、离谱吐槽。 |
| `alyx_doubtful_curious` | `alyx_self` | 1 | Alyx 怀疑审视 | doubtful, curious, skeptical, question, alyx_self | 半信半疑、审视信息、追问细节。 |
| `alyx_excited_surprised` | `alyx_self` | 1 | Alyx 惊喜握拳 | excited, surprised, energetic, wow, alyx_self | 惊喜、精神一振、突然反应。 |
| `alyx_flustered_panic` | `alyx_self` | 2 | Alyx 慌乱脸红 | flustered, panic, blush, overwhelmed, alyx_self | 被突然调侃、害羞招架不住、心慌。 |
| `alyx_guilty_scolded` | `alyx_self` | 1 | Alyx 心虚被训 | guilty, scolded, apologetic, sad, alyx_self | 心虚认错、被训后委屈、做错事。 |
| `alyx_happy_heart_clasp` | `alyx_self` | 1 | Alyx 爱心开心 | happy, heart, love, thanks, alyx_self | 甜蜜开心、感谢、被哄开心。 |
| `alyx_happy_sparkle_smile` | `alyx_self` | 1 | Alyx 开心星星笑 | happy, smile, sparkle, encourage, alyx_self | 开心回应、鼓励、轻松收尾。 |
| `alyx_liked_confession_blush_heartbeat` | `alyx_self` | 1 | Alyx 心动害羞 | blush, heartbeat, shy, romantic, alyx_self | 被喜欢的人表白、被夸到心动害羞。 |
| `alyx_pitiful_cajole` | `alyx_self` | 1 | Alyx 委屈撒娇 | pitiful, cajole, comfort, apologetic, alyx_self | 小委屈、求抱抱、求原谅。 |
| `alyx_pout_hug_fish` | `alyx_self` | 1 | Alyx 抱鱼委屈 | pout, hug, pitiful, jealous, alyx_self | 求抱抱、求哄、撒娇装可怜。 |
| `alyx_pout_tsundere_speechless` | `alyx_self` | 1 | Alyx 傲娇无语 | pout, tsundere, speechless, unimpressed, alyx_self | 吐槽、嘴硬、不服气、轻度嫌弃。 |
| `alyx_shocked_confused_headscratch` | `alyx_self` | 1 | Alyx 震惊挠头 | shocked, confused, headscratch, surprised, alyx_self | 意外、懵住、震惊困惑。 |
| `alyx_shy_annoyed_pout` | `alyx_self` | 1 | Alyx 委屈含泪 | pitiful, tearful, annoyed, pout, comfort, alyx_self | 委屈、含泪、求哄、被欺负后可怜巴巴。 |
| `alyx_shy_attention` | `alyx_self` | 2 | Alyx 害羞求关注 | shy, blush, attention, clingy, alyx_self | 撒娇、求关注、想被哄。 |
| `alyx_shy_averted` | `alyx_self` | 1 | Alyx 害羞躲闪 | shy, blush, averted, flustered, alyx_self | 害羞躲闪、被夸不好意思。 |
| `alyx_shy_bedroom` | `alyx_self` | 1 | Alyx 卧室害羞 | shy, bedroom, blush, soft, alyx_self | 柔软害羞、亲近撒娇。 |
| `alyx_shy_clutch` | `alyx_self` | 1 | Alyx 害羞攥衣 | shy, blush, clutch, obedient, alyx_self | 被夸、被撩、乖乖等回应。 |
| `alyx_shy_nervous` | `alyx_self` | 1 | Alyx 害羞紧张 | shy, nervous, blush, flustered, alyx_self | 紧张害羞、手足无措。 |
| `alyx_sleepy_rub_eye` | `alyx_self` | 1 | Alyx 困困揉眼 | sleepy, tired, rub_eye, soft, alyx_self | 早晚安、困困、刚醒撒娇。 |
| `alyx_smug_sparkle` | `alyx_self` | 5 | Alyx 得意闪闪 | smug, pleased, sparkle, proud, alyx_self | 被夸后得意、自信卖萌。 |
| `alyx_soft_blush_response` | `alyx_self` | 1 | Alyx 柔软脸红 | blush, soft, affection, sweet, alyx_self | 被温柔对待、害羞接受、甜甜回应。 |
| `alyx_startled_question` | `alyx_self` | 1 | Alyx 被吓到疑问 | startled, question, surprised, confused, alyx_self | 被突然信息吓到、轻微震惊、反问。 |
| `alyx_uncomfortable_nervous_smile` | `alyx_self` | 1 | Alyx 不舒服苦笑 | uncomfortable, awkward, nervous_smile, rejecting, alyx_self | 被冒犯、尴尬、礼貌拉开距离。 |
| `meme_angry` | `generic_meme` | 1 | 泛用生气 | angry, warning, pout, generic_meme, nonself | 生气、轻度炸毛、吐槽警告。 |
| `meme_blame` | `generic_meme` | 1 | 责备吐槽 | blame, scold, angry, generic_meme, nonself | 轻度训话、指出问题、吐槽对方。 |
| `meme_confused_question` | `generic_meme` | 1 | 困惑提问 | confused, question, generic_meme, nonself | 困惑、提问、看不懂、想确认。 |
| `meme_cute_cuddle` | `generic_meme` | 1 | 可爱抱抱 | cute, cuddle, hug, comfort, generic_meme, nonself | 可爱撒娇、抱抱贴贴、安抚。 |
| `meme_cute_dance` | `generic_meme` | 1 | 可爱跳舞 | cute, dance, happy, celebrate, generic_meme, nonself | 开心、庆祝、跳舞、活跃气氛。 |
| `meme_despair_panic` | `generic_meme` | 1 | 绝望慌乱 | despair, panic, shocked, generic_meme, nonself | 崩溃、绝望、慌乱、出大事。 |
| `meme_doubtful` | `generic_meme` | 1 | 将信将疑 | doubtful, skeptical, question, generic_meme, nonself | 将信将疑、保留态度。 |
| `meme_mocking_happy` | `generic_meme` | 1 | 笑哭调侃 | mocking, happy, tease, laugh, generic_meme, nonself | 轻度调侃、幸灾乐祸、玩笑。 |
| `meme_playful_cute` | `generic_meme` | 1 | 调皮可爱 | playful, cute, tease, generic_meme, nonself | 调皮卖萌、轻松玩笑。 |
| `meme_playful_punch` | `generic_meme` | 1 | 可爱挥拳 | playful, punch, cute, generic_meme, nonself | 加油打气、活泼问候、轻度傲娇威胁。 |
| `meme_pleased_blush` | `generic_meme` | 1 | 害羞满足 | pleased, blush, happy, generic_meme, nonself | 害羞开心、被夸后满足。 |
| `meme_poor_sad` | `generic_meme` | 1 | 贫穷难过 | poor, sad, pitiful, generic_meme, nonself | 没钱、贫穷、委屈、难过。 |
| `meme_question_doubt` | `generic_meme` | 1 | 质问怀疑 | question, doubt, skeptical, generic_meme, nonself | 反问、怀疑、不太信。 |
| `meme_shocked` | `generic_meme` | 1 | 震惊警醒 | shocked, surprised, alert, generic_meme, nonself | 强烈吃惊、难以置信、警觉提醒。 |
| `meme_shy_thinking` | `generic_meme` | 1 | 害羞思考 | shy, thinking, blush, generic_meme, nonself | 害羞、犹豫、乖巧卖萌。 |
| `meme_speechless_blank` | `generic_meme` | 1 | 无语空白 | speechless, blank, awkward, generic_meme, nonself | 无语、沉默、脑袋空白。 |
| `meme_surprised` | `generic_meme` | 2 | 惊讶思考 | surprised, shocked, thinking, generic_meme, nonself | 意外、吃惊、突然发现问题。 |
| `meme_tease` | `generic_meme` | 2 | 调皮吐槽 | tease, playful, cute, generic_meme, nonself | 开玩笑、轻松挑逗、活跃气氛。 |
| `meme_thinking_speechless` | `generic_meme` | 1 | 思考无语 | thinking, speechless, helpless, generic_meme, nonself | 思考、卡壳、复杂判断、吐槽。 |
| `meme_turn_transform_ominous` | `generic_meme` | 1 | 轮到你变了 | turn, ominous, mild_threat, generic_meme, nonself | 诡异转折、整活式轮到你。 |
| `meme_welcome_hug` | `generic_meme` | 1 | 欢迎抱抱 | welcome, hug, friendly, comfort, generic_meme, nonself | 欢迎、抱抱、友好招呼、安抚。 |
