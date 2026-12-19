# iPhone离线准备结论 2026-12-19 08:14起(iPhone已拔离线,未碰手机)

## GPT材料包
- GPT思考额度12-24恢复,Instant不用、不上传文件。材料包=本目录:iphone_runner_patched.py+diff要点(下)+test_offline.py结果+coord_3device_patched.py+test_coord3.py结果+follow-list-clean.md+本文件。标:GPT缺席未审,12-24额度恢复后新session(gpt-6.1-terra思考高)只给事实不预设结论,代码走GitHub链接不上传。本地模型粗筛本轮未做,不冒充。

## 超时45代码审查+离线测试(已改,待部署Windows文件+git,stop在不运行)
审查发现并已修:
1. launch() timeout35与tap/session45不一致 -> 45。
2. swipe drag超时立刻发actions兜底=弃在途请求同tap旧bug -> 超时等ready60抛上层,不兜底。
3. ensure_session内launch失败sid残留且bundle未标 -> sid保留、bundle=None可查,等ready同sid重试,不重建堵死。
4. goto launch失败立刻弃sid重建(08:06挂死) -> wait_ready60未恢复整轮导航退出不弃在途;goto总时限240秒出口(原8次x90秒无上限挂6分钟)。
5. enter_room点头像异常CANDIDATE残留锁死导航 -> 异常解一级锁返回。
6. 看板截图:shot_success原只写路径文本无draw_at/rounds无shot字段 -> alog带shot/prize/draw_at/confirmed,rounds带shot(未确认None)。
离线测试 test_offline.py 6/6 PASS(launch45/swipe不兜底/sid保留/CANDIDATE解/goto退出保sid/截图字段)。真机未验,不称已修好。

## 三种拉起20次统计(脚本备好未跑)
launch20_test.py:A绑设置建会话+launch / B复用sid只launch / C go-ios launch。各20次,stop在拒绝运行,连续3次挂死停该方式,ok须截图识字确认在抖音内才算真成功。

## go-ios官方下载核校验(完成,不安装系统)
danielpaulus/go-ios v1.3.2 go-ios-win.zip 8,824,605字节 sha256=939c6bcaafed183a92afb9f79cc11b1f935fa6389bfc94d3902e3f52c4dff3fe 与GitHub release digest一致,内含ios.exe。Windows需wintun仅iOS17+隧道用,本机14.3不用装。部署=解压到C:\fudai-iphone\tools\go-ios\便携运行,回滚=删目录。

## WDA v13.2.0官方包(下载核完,不安装)
appium/WebDriverAgent v13.2.0 WebDriverAgentRunner-Runner.zip 1,161,764字节 sha256=448ffe591cf64abf7ff0751897b6860cd45b8032b39677a5dd79f827c4d781cc 与官方digest一致。Info.plist MinimumOSVersion=13.0(14.3过安装门槛),DTSDK iphoneos18.4;官方文档v13+预装路线要求iOS17+,运行时是否调用17+API崩溃未证。安装计划(插回且用户拍板才做):Sideloadly重签(用户输密码)->信任开发者->更新MuseWdaProxy -B bundle后缀->status/截图/点按/拉抖音各20次对比现4.15.1。回滚:重装现WDA-4.15.1-ios14.ipa(2,699,555字节在C:\iphone-wda)同流程,约12-25免费签名到期一并处理。未拍板不装。

## 关注清单离线整理(完成)
follow-list-clean.md:85变体去重核心19间量级表+碎片剔除+执行顺序。config名单31≠账号已关注27,插回逐个读回。

## 三台协同认领(离线改+测,不部署)
coord_win.py peer_of只认huawei/xiaomi第一台:iPhone守房华为看不见、iPhone只看华为漏小米。coord_3device_patched.py:peers_of三台+merged_peer(decide合并视图)+try_scan/try_join逐台查。test_coord3.py PASS(scan三台互斥/join同批次拦/异房放行/decide见小米守房skip_other)。部署须合批安全空档改C:\fudai\runner\coord.py并同步小米份+双台重启验证,本轮不部署不打断华为小米。

## 看板格式截图匹配离线核
status-now字段ts/room/doing/last/guard/queue/stats/mode/code_ver与华为同格式;actions字段ts_start/ts_end/dur_ms/room/action/result/code_ver/mode/device=iphone。缺口已修:截图alog补shot/draw_at/confirmed、rounds补shot。合成样本匹配口径:同台iphone+同room+draw_at相等+confirmed=true才贴图,未确认shot=None不贴。真机首轮成功后须验看板真贴上。

## 供电验证口径(插回测)
基线:3W/500mA,+26mA待机回升48%,跑抖音净放电。口径:插回先读电量/充电电流/适配器功率,亮度最低下跑抖音巡房15分钟,电量不降且电流>=0才算供电够;仍净放电换线/头(需用户)或降频巡房,不硬跑到关机。每15分钟记电量趋势入actions。

## 插回第一步
1.确认单操作方+删stop前先只读:进程无runner/watchdog、status时间、电量充电读数。
2.供电15分钟口径先行,同时截图20次稳定性+launch20方式B(复用sid)先测,不直接正式抽。
3.B达标(20次>=18真成功且无挂死)再删stop单套启动巡房真实一轮参加核验守房截图上看板;不达标测A/C或等GPT/WDA v13拍板。
