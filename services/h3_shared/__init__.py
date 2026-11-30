"""h3 双服务共享内核（单一代码源，两服务 import 同一份——2026-11-28 用户定稿）。

取代「A 类文件手工镜像同步」：engine 骨架（错误码 / EngineState / HTTP handler）
收敛到本包，image / video 服务只保留服务特化分支。改共享代码只改这里。
"""
