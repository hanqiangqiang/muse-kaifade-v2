# 两个独立只读看板

**入口**　Token 用量看 [token-board/index.html](token-board/index.html)，手机抽奖看 [phone-board/index.html](phone-board/index.html)。解压后分别用浏览器直接打开，无需安装和联网。手机预览见 [用量](screenshots/token-phone.png) 和 [抽奖](screenshots/phone-phone.png)，宽屏见 [用量](screenshots/token-mac.png) 和 [抽奖](screenshots/phone-mac.png)。

**数据接入**　随包的数字、账号、活动和时间均为虚构示例。没有接入真实账单、抽奖程序或截图，没有密钥。每个入口只有一个名为 DATA 的 JSON 区，与同目录的 data.example.json 内容相同，离线预览使用该区。正式部署时把两个目录放在有访问控制的静态网站上，由数据提供方按各自示例生成同目录 data.json，设置 example 为 false，入口使用 index.html?live=1。换数据只需原子替换 data.json，无需改代码。正式入口只读该文件，失败不回退到示例。不要把真实数据放入公共仓库。所有操作只读，不调用模型。

**通用字段**　example 是示例标记，asOf 为整包真实截至时间，expiresAt 为下次应更新的截止时间，均为带时区的 ISO 8601 时间，显示按北京时间。示例时钟从 asOf 起走，实际数据按设备时钟判旧。过期、跨日或刷新失败明确标旧并保留原时间，首次失败显示无数据。5、10、20、30 秒退避，之后每 30 秒重试。缺项用 null，0 仅表示确认是零，空列表表示已核实为空。正式入口读取整份快照，数据提供方应一次生成同批次完整记录。

## Token 用量

建议账单与任务记录每天 08、15、21 点汇总，schedule 是更新说明，实际按 expiresAt 判断，网页每分钟内复查。日期按自然日，数量为非负整数。

|字段|含义|
|---|---|
|accounts[]|固定顺序为本账号、互联账户。name 显示名，days 为逐日记录。|
|days[]|date 为 YYYY-MM-DD，input 输入量，output 输出量，合计为两者之和。extraTokens 为其中额外部分，余下为免费。tasks 是类别名到用量的映射，每天使用同一组类别，合计必须等于当日总数。|
|weekly / extra|分别为免费周额度、额外额度。limit 总额，remaining 余额，spentToday 当天扣减，resetAt 重置时刻。各自在同一额度单位内计算比例，不拿历史 Token 倒推额度。|
|handoff|unassigned 是归属不清的用量，comparable 表示两边成本能否类比。jobs 每项是一件当日工作，name 名称，local 本账号花费，partner 对方花费，status 进度。仅可比时按对方用量减本方核对用量估算节省。|

## 手机抽奖

由两台手机的轮次、支付、结果通知和直播间观察记录生成。抽奖时约 2 分钟一份，休息约 10 分钟一份，提前开抽立即更新。单机超过 3 分钟未上报单独标红并停走秒。

|字段|含义|
|---|---|
|period / nextCheck / notice|当前时段说明、下次补查时间、已去重提醒文字，无提醒填空字符串。|
|devices[]|按固定槽位 0、1 对应两台。name 简称，model 型号，account 账号昵称，updatedAt 最后上报，state 为“守房”或停抽、断连等状态文字，currentId 指向当前轮 id，非守房可空。reason 停止原因和时刻，next 下一步。|
|days|按 YYYY-MM-DD 存逐轮数组。开奖日从 08:00 到次日 08:00 前。id 是包含设备和账号归属的唯一轮次标识，device 是设备槽位。host 主播，prize 奖品全称，type 取 iPhone、其他手机、iPad 平板或 MacBook，drawAt 开奖时间。|
|每轮状态|entry 取已确认、已参加、状态不明、没参加上、只进房。result 取未开奖、待查、中奖、未中、未参加。已开奖未查清均记待查，中奖须有通知或中奖卡。reason 是卡点，无则写空字符串。fee 为免费、钻石或抖币，付费每笔 1 单位。paidAt 为付款时刻。|
|proof|没有截图填 null。有图时 id 须与本轮一致，at 为拍摄时间，image 为 PNG 或 JPEG 的 Base64 数据网址。仅展示已确认且开奖前的同轮凭据。|
|queue[]|复用 host、prize、type、drawAt、device，未派发的 device 填 null。reminded 表示用户提醒，优先排在前面。|
|supply / rooms[]|live 确认在播数，iphone 其中 iPhone 间数，hour 最近完整观测小时起点，allRounds 和 iphoneRounds 分别为该小时全部和 iPhone 可抽轮数，按直播间和轮次去重。rooms 每项的 host、prize、note 为主播、上轮奖品、变化或再看安排。|

**验收**　手机 390 宽单列，Mac 1440 宽双列。切账号和日期看任务排行，切手机和奖品核对今日、历史与待查明细。修改一份私有 data.json 后验证页面随之更新。删掉余额或队列要显示无数据，将 expiresAt 调到过去要标旧。截图来自示例，未做真机和真实数据联调。
