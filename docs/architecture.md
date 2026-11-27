# 架构

## 总览

LuHui 是 Windows 本地音乐播放器。WinUI 3 原生外壳负责界面、队列与系统集成；Python 回环服务负责曲库、元数据、SQLite、FFmpeg 解码与 WASAPI 输出。两条进程通过带随机令牌的 HTTP API 通信，不访问互联网。

## 边界

- `native/SaltPlayer.Native`：窗口、页面、播放队列、SMTC、托盘、设置与无障碍。
- `sp/api.py`：本地 API、协议校验、分页、备份与播放控制。
- `sp/db.py`：SQLite schema、迁移、事务与查询。
- `sp/scanner.py`：文件夹遍历、增量读取、失效标记与扫描/清理串行化。
- `sp/audioplay.py`：FFmpeg 流式解码、DSP、预解码、共享/独占生命周期。
- `sp/wasapi.py`：WASAPI COM 端点、格式协商与独占流。
- `web/`：浏览器调试壳，不是原生壳的运行时依赖。

## 关键不变式

1. 所有 API 模式都有令牌；浏览器同源页面使用 HttpOnly Cookie，原生壳使用请求头。
2. 扫描与失效清理互斥；清理前再次确认文件不存在。
3. 音频 `play/seek/stop` 串行，`state()` 只读，EOF 由设备消费路径结算。
4. 严格 bit-perfect 关闭内部淡入；任何实际样本处理都会翻转结论。
5. 歌曲、收藏、歌单使用游标分页；游标绑定查询指纹、曲库写入代际、唯一排序键和随机种子。队列/历史写入不抬曲库代际；真曲库变化返回 `409 cursor_stale`，客户端从第一页重启而不是静默偏移。
6. 原生普通浏览按页加载，离开歌曲视图释放页；A–Z 只常驻字母计数，曲目按字母块懒加载。
7. 歌单删除与恢复是单事务；备份恢复与扫描互斥，校验暂存副本后原子替换并保留原库。
8. 队列保存不截断；并发保存串行并合并期间变化，恢复位置按当前曲目 ID 重定位。
9. 数据库迁移失败要显式报错；备份恢复前执行 integrity check，并保留原库。
10. 智能歌单保存有界 JSON 规则并实时查询；字段/运算符来自白名单，用户值只作为 SQLite 参数，拒绝任意 SQL、脚本和网络操作。
11. schema v2 升级前自动生成 SQLite backup API 一致快照；备份失败不推进 `user_version`。

## 后续模块化

`MainWindow.xaml.cs` 与 `web/app.js` 仍较大。下一步按页面与状态边界拆 partial class / ES module，不改变公开事件和 API 契约。
