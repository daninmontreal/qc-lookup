#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
索引包生成工具（Python 版，逻辑与 build-index-pack.js 完全一致，产出的包可互换导入）：
逐市下载评估名册 XML → 流式建索引 → 按指定分块大小打包成 .pack 文件

用法: python3 build_index_pack.py [分块大小MB] [--all] [--limit N] [--codes 代码,代码]
  python3 build_index_pack.py             大蒙特利尔 82 市，每包 ≤50 MB（默认）
  python3 build_index_pack.py 25          每包 ≤25 MB
  python3 build_index_pack.py 25 --all    全省 1,105 市，每包 ≤25 MB
  --limit N 只建前 N 个市；--codes 57005,66023 只建指定市（测试/补建用）
  --out 目录 指定包的生成目录（默认当前目录）；--no-update 跳过目录自动更新
  --pause 毫秒 每建完一个城市停顿一下再继续（全省构建时服务器容易因请求太密
  而拒绝连接，--pause 1500 能明显减少失败；失败的城市结尾还会统一重试一次）
  python3 build_index_pack.py --update-dir [--out 目录]
      只刷新目录并生成 muni-data.js（不建包）：把生成的文件覆盖到插件源码目录里，
      插件重新加载、油猴重新打包后就用上新目录。正常建包时若刷新成功也会顺带生成。
  python3 build_index_pack.py --test "210-5175 R. Mackenzie, Montréal"
      测试模式：不建包，读同目录已有的 qc-roll-pack*.pack，给出地址就返回该房产的
      具体信息（年份/面积/评估价/matricule/整栋户数），逻辑与程序里的查询一致。
      注意：同一城市不要在目录里放两套包（旧包+新包），会重复计数。
  python3 build_index_pack.py --test-pc "H4P 1C3"
      邮编测试：读同目录的 qc-postal-pack*.pack，列出该邮编下的全部地址
      （与插件里「输邮编选地址」的列表一致）。
  邮编段：建包时默认同时建。数据来自魁省官方地址库 RQA（Référentiel québécois
  des adresses，每月更新，含门牌/街道/单元/邮编），按同一批城市的范围生成，
  单独成文件 qc-postal-pack-partN.pack（RQA 每月更新、名册一年一版，分开后每月
  只重建邮编包即可；导入时与名册包一次多选）。RQA 压缩包（822 MB）缓存在输出
  目录的 RQA_CSV.zip，存在就复用；下载中断后再跑同一命令会断点续传（临时文件
  RQA_CSV.zip.tmp），不会从头下；--rqa-refresh 强制重新下载；--rqa 路径 用现成
  的 zip/csv；--no-postal 本次不建邮编段；--postal-only 只建邮编段、不建名册包
  （每月更新邮编时用，不必重下名册 XML）。邮编段目前只有 Python 版建，JS 版随后。
  --zip：建完后把本次生成的所有包文件打成一个 qc-packs.zip（约原体积的 23%）
  并删掉散文件，方便存放/传输；插件（v0.18.0+）和 --test/--test-pc 都能直接读
  这个 zip，不必先解压。
  网络下载遇到证书校验失败（公司代理证书/个别政府站证书链问题）时，工具会打印
  一次警告并改用不校验证书重试（下载的均为政府公开数据文件）。

依赖：只需要 Python 3 标准库，不用装任何包。市镇目录已内嵌在本文件里（快照
  2026-12-03），构建时会自动联网更新（季度索引 ∪ 年度索引 + 市镇名录，体积沿用
  快照、新增市现测），更新失败就用内嵌快照，不耽误建包。若脚本同目录或上一级
  insurance-intake-extension/ 里有 muni-data.js，--no-update 时优先用它。
  索引的建法（字段、街道键、排序）是 mamh.js 的等价移植，两边产出一字节不差。

输出: qc-roll-pack-part1.pack、part2.pack …（写到 --out 指定目录，默认当前目录；
  与已有包同放一目录时请先改名或移走）
  每个都是独立有效的 QCROLLPACK1 索引包，程序里「导入索引包」可一次多选导入。
  分块按行边界切：城市比一包大时会被拆成多个条目（清单里同 code、带 p 序号），
  导入时逐块存成多段——所以任何城市都能切到任意小的包（例：25 MB 适配 GitHub 网页上传）。

只需要 Python 3 标准库，不用装任何包。
"""
import codecs
import csv
import datetime
import io
import json
import os
import re
import ssl
import sys
import time
import unicodedata
import urllib.request
from concurrent.futures import ThreadPoolExecutor

# ---------------- 参数 ----------------
args = sys.argv[1:]
ALL = '--all' in args
NO_UPDATE = '--no-update' in args
UPDATE_DIR = '--update-dir' in args
NO_POSTAL = '--no-postal' in args
POSTAL_ONLY = '--postal-only' in args
ZIP = '--zip' in args
RQA_REFRESH = '--rqa-refresh' in args
LIMIT = 0
CODES = None
TEST_ADDR = None
TEST_PC = None
RQA_PATH = None
OUT_DIR = None
PAUSE_MS = 0
CHUNK_MB = 50.0
i = 0
while i < len(args):
    a = args[i]
    if a == '--limit' and i + 1 < len(args):
        LIMIT = int(args[i + 1]); i += 2; continue
    if a == '--codes' and i + 1 < len(args):
        CODES = args[i + 1].split(','); i += 2; continue
    if a == '--test' and i + 1 < len(args):
        TEST_ADDR = args[i + 1]; i += 2; continue
    if a == '--test-pc' and i + 1 < len(args):
        TEST_PC = args[i + 1]; i += 2; continue
    if a == '--rqa' and i + 1 < len(args):
        RQA_PATH = args[i + 1]; i += 2; continue
    if a == '--out' and i + 1 < len(args):
        OUT_DIR = args[i + 1]; i += 2; continue
    if a == '--pause' and i + 1 < len(args):
        PAUSE_MS = int(args[i + 1]); i += 2; continue
    if re.fullmatch(r'\d+(\.\d+)?', a):
        CHUNK_MB = float(a)
    i += 1
if CHUNK_MB <= 0:
    sys.exit('✗ 分块大小必须是正数（单位 MB），例: python3 build_index_pack.py 25')
LIMIT_BYTES = int(CHUNK_MB * 1048576)

# ---------------- 市镇目录：内嵌快照 + 构建时自动联网更新 ----------------
_here = os.path.dirname(os.path.abspath(__file__))
# 包的生成/读取目录：--out 指定，默认当前目录
OUT_DIR = os.path.abspath(OUT_DIR) if OUT_DIR else os.getcwd()

# 内嵌目录快照（与 muni-data.js 同一份数据，生成于 2026-12-03；下面是占位，发布时注入）
MUNI_SNAPSHOT = json.loads(
    '{"asOf":"2026-12-03","list":[{"c":"30090","n":"Courcelles","r":"","m":"","s":1050258,"u":"https://mamh.gouv.qc.ca/role/RM30090.xml"},{"c":"93020","n":"Hébertville","r":"","m":"","s":2839204,"u":"https://mamh.gouv.qc.ca/role/RM93020.xml"},{"c":"93025","n":"Hébertville-Station","r":"","m":"","s":981976,"u":"https://mamh.gouv.qc.ca/role/RM93025.xml"},{"c":"14085","n":"La Pocatière","r":"","m":"","s":2378409,"u":"https://mamh.gouv.qc.ca/role/RM14085.xml"},{"c":"93030","n":"Saint-Bruno","r":"","m":"","s":2086753,"u":"https://mamh.gouv.qc.ca/role/RM93030.xml"},{"c":"14080","n":"Saint-Onésime-d\'Ixworth","r":"","m":"","s":1115338,"u":"https://mamh.gouv.qc.ca/role/RM14080.xml"},{"c":"14090","n":"Sainte-Anne-de-la-Pocatière","r":"","m":"","s":1521351,"u":"https://mamh.gouv.qc.ca/role/RM14090.xml"},{"c":"86042","n":"Rouyn-Noranda","r":"Abitibi-Témiscamingue","m":"","s":36989146,"u":"https://mamh.gouv.qc.ca/role/RM86042.xml"},{"c":"88057","n":"Amos","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":8552234,"u":"https://donneesouvertes.affmunqc.net/role/RL88057_2026.xml"},{"c":"88022","n":"Barraute","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":1963709,"u":"https://mamh.gouv.qc.ca/role/RM88022.xml"},{"c":"88070","n":"Berry","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":695629,"u":"https://mamh.gouv.qc.ca/role/RM88070.xml"},{"c":"88005","n":"Champneuf","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":171307,"u":"https://mamh.gouv.qc.ca/role/RM88005.xml"},{"c":"88030","n":"La Corne","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":997172,"u":"https://mamh.gouv.qc.ca/role/RM88030.xml"},{"c":"88012","n":"La Morandière-Rochebaucourt","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":700072,"u":"https://mamh.gouv.qc.ca/role/RM88012.xml"},{"c":"88045","n":"La Motte","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":585077,"u":"https://mamh.gouv.qc.ca/role/RM88045.xml"},{"c":"88035","n":"Landrienne","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":831318,"u":"https://mamh.gouv.qc.ca/role/RM88035.xml"},{"c":"88080","n":"Launay","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":313475,"u":"https://mamh.gouv.qc.ca/role/RM88080.xml"},{"c":"88090","n":"Preissac","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":1273032,"u":"https://mamh.gouv.qc.ca/role/RM88090.xml"},{"c":"88065","n":"Saint-Dominique-du-Rosaire","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":557292,"u":"https://mamh.gouv.qc.ca/role/RM88065.xml"},{"c":"88040","n":"Saint-Marc-de-Figuery","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":845871,"u":"https://mamh.gouv.qc.ca/role/RM88040.xml"},{"c":"88050","n":"Saint-Mathieu-d\'Harricana","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":621069,"u":"https://mamh.gouv.qc.ca/role/RM88050.xml"},{"c":"88085","n":"Sainte-Gertrude-Manneville","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":703528,"u":"https://mamh.gouv.qc.ca/role/RM88085.xml"},{"c":"88075","n":"Trécesson","r":"Abitibi-Témiscamingue","m":"MRC Abitibi","s":1072745,"u":"https://mamh.gouv.qc.ca/role/RM88075.xml"},{"c":"87050","n":"Authier","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":343377,"u":"https://mamh.gouv.qc.ca/role/RM87050.xml"},{"c":"87100","n":"Authier-Nord","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":403682,"u":"https://mamh.gouv.qc.ca/role/RM87100.xml"},{"c":"87095","n":"Chazel","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":372270,"u":"https://mamh.gouv.qc.ca/role/RM87095.xml"},{"c":"87110","n":"Clermont","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":469973,"u":"https://mamh.gouv.qc.ca/role/RM87110.xml"},{"c":"87075","n":"Clerval","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":633371,"u":"https://mamh.gouv.qc.ca/role/RM87075.xml"},{"c":"87005","n":"Duparquet","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":531926,"u":"https://mamh.gouv.qc.ca/role/RM87005.xml"},{"c":"87085","n":"Dupuy","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":925653,"u":"https://mamh.gouv.qc.ca/role/RM87085.xml"},{"c":"87020","n":"Gallichan","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":600534,"u":"https://mamh.gouv.qc.ca/role/RM87020.xml"},{"c":"87080","n":"La Reine","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":597610,"u":"https://mamh.gouv.qc.ca/role/RM87080.xml"},{"c":"87090","n":"La Sarre","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":4048876,"u":"https://mamh.gouv.qc.ca/role/RM87090.xml"},{"c":"87058","n":"Macamic","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":1901970,"u":"https://mamh.gouv.qc.ca/role/RM87058.xml"},{"c":"87115","n":"Normétal","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":556221,"u":"https://mamh.gouv.qc.ca/role/RM87115.xml"},{"c":"87025","n":"Palmarolle","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":1166779,"u":"https://mamh.gouv.qc.ca/role/RM87025.xml"},{"c":"87035","n":"Poularies","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":654423,"u":"https://mamh.gouv.qc.ca/role/RM87035.xml"},{"c":"87010","n":"Rapide-Danseur","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":512415,"u":"https://mamh.gouv.qc.ca/role/RM87010.xml"},{"c":"87015","n":"Roquemaure","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":581616,"u":"https://mamh.gouv.qc.ca/role/RM87015.xml"},{"c":"87120","n":"Saint-Lambert","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":229253,"u":"https://mamh.gouv.qc.ca/role/RM87120.xml"},{"c":"87030","n":"Sainte-Germaine-Boulé","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":794202,"u":"https://mamh.gouv.qc.ca/role/RM87030.xml"},{"c":"87070","n":"Sainte-Hélène-de-Mancebourg","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":392004,"u":"https://mamh.gouv.qc.ca/role/RM87070.xml"},{"c":"87042","n":"Taschereau","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":974563,"u":"https://mamh.gouv.qc.ca/role/RM87042.xml"},{"c":"87105","n":"Val-Saint-Gilles","r":"Abitibi-Témiscamingue","m":"MRC Abitibi-Ouest","s":161849,"u":"https://mamh.gouv.qc.ca/role/RM87105.xml"},{"c":"89050","n":"Belcourt","r":"Abitibi-Témiscamingue","m":"MRC La Vallée-de-l\'Or","s":386370,"u":"https://mamh.gouv.qc.ca/role/RM89050.xml"},{"c":"89015","n":"Malartic","r":"Abitibi-Témiscamingue","m":"MRC La Vallée-de-l\'Or","s":1769101,"u":"https://mamh.gouv.qc.ca/role/RM89015.xml"},{"c":"89010","n":"Rivière-Héva","r":"Abitibi-Témiscamingue","m":"MRC La Vallée-de-l\'Or","s":1479147,"u":"https://mamh.gouv.qc.ca/role/RM89010.xml"},{"c":"89040","n":"Senneterre","r":"Abitibi-Témiscamingue","m":"MRC La Vallée-de-l\'Or","s":3899369,"u":"https://mamh.gouv.qc.ca/role/RM89040.xml"},{"c":"89045","n":"Senneterre","r":"Abitibi-Témiscamingue","m":"MRC La Vallée-de-l\'Or","s":1303022,"u":"https://mamh.gouv.qc.ca/role/RM89045.xml"},{"c":"89008","n":"Val-d\'Or","r":"Abitibi-Témiscamingue","m":"MRC La Vallée-de-l\'Or","s":18658858,"u":"https://donneesouvertes.affmunqc.net/role/RL89008_2026.xml"},{"c":"85020","n":"Béarn","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":755261,"u":"https://mamh.gouv.qc.ca/role/RM85020.xml"},{"c":"85065","n":"Belleterre","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":385059,"u":"https://mamh.gouv.qc.ca/role/RM85065.xml"},{"c":"85030","n":"Duhamel-Ouest","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":993882,"u":"https://mamh.gouv.qc.ca/role/RM85030.xml"},{"c":"85055","n":"Fugèreville","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":497764,"u":"https://mamh.gouv.qc.ca/role/RM85055.xml"},{"c":"85095","n":"Guérin","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":562595,"u":"https://mamh.gouv.qc.ca/role/RM85095.xml"},{"c":"85010","n":"Kipawa","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":509085,"u":"https://mamh.gouv.qc.ca/role/RM85010.xml"},{"c":"85070","n":"Laforce","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":261868,"u":"https://mamh.gouv.qc.ca/role/RM85070.xml"},{"c":"85060","n":"Latulipe-et-Gaboury","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":475390,"u":"https://mamh.gouv.qc.ca/r'
    'ole/RM85060.xml"},{"c":"85052","n":"Laverlochère-Angliers","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":1072981,"u":"https://mamh.gouv.qc.ca/role/RM85052.xml"},{"c":"85037","n":"Lorrainville","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":891794,"u":"https://mamh.gouv.qc.ca/role/RM85037.xml"},{"c":"85075","n":"Moffet","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":518642,"u":"https://mamh.gouv.qc.ca/role/RM85075.xml"},{"c":"85100","n":"Nédélec","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":547610,"u":"https://mamh.gouv.qc.ca/role/RM85100.xml"},{"c":"85090","n":"Notre-Dame-du-Nord","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":902480,"u":"https://mamh.gouv.qc.ca/role/RM85090.xml"},{"c":"85105","n":"Rémigny","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":785778,"u":"https://mamh.gouv.qc.ca/role/RM85105.xml"},{"c":"85045","n":"Saint-Bruno-de-Guigues","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":1158653,"u":"https://mamh.gouv.qc.ca/role/RM85045.xml"},{"c":"85015","n":"Saint-Édouard-de-Fabre","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":645946,"u":"https://mamh.gouv.qc.ca/role/RM85015.xml"},{"c":"85085","n":"Saint-Eugène-de-Guigues","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":683333,"u":"https://mamh.gouv.qc.ca/role/RM85085.xml"},{"c":"85005","n":"Témiscaming","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":1842849,"u":"https://mamh.gouv.qc.ca/role/RM85005.xml"},{"c":"85025","n":"Ville-Marie","r":"Abitibi-Témiscamingue","m":"MRC Témiscamingue","s":1329986,"u":"https://mamh.gouv.qc.ca/role/RM85025.xml"},{"c":"14050","n":"Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":1016936,"u":"https://mamh.gouv.qc.ca/role/RM14050.xml"},{"c":"14082","n":"La Pocatière","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":4916448,"u":"https://mamh.gouv.qc.ca/role/RM14082.xml"},{"c":"14005","n":"Mont-Carmel","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":1701810,"u":"https://mamh.gouv.qc.ca/role/RM14005.xml"},{"c":"14065","n":"Rivière-Ouelle","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":1511619,"u":"https://mamh.gouv.qc.ca/role/RM14065.xml"},{"c":"14035","n":"Saint-Alexandre-de-Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":2142876,"u":"https://mamh.gouv.qc.ca/role/RM14035.xml"},{"c":"14040","n":"Saint-André-de-Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":846003,"u":"https://mamh.gouv.qc.ca/role/RM14040.xml"},{"c":"14010","n":"Saint-Bruno-de-Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":1531043,"u":"https://mamh.gouv.qc.ca/role/RM14010.xml"},{"c":"14055","n":"Saint-Denis-De La Bouteillerie","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":955866,"u":"https://mamh.gouv.qc.ca/role/RM14055.xml"},{"c":"14075","n":"Saint-Gabriel-Lalemant","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":971956,"u":"https://mamh.gouv.qc.ca/role/RM14075.xml"},{"c":"14045","n":"Saint-Germain-de-Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":475239,"u":"https://mamh.gouv.qc.ca/role/RM14045.xml"},{"c":"14030","n":"Saint-Joseph-de-Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":742781,"u":"https://mamh.gouv.qc.ca/role/RM14030.xml"},{"c":"14070","n":"Saint-Pacôme","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":1282352,"u":"https://mamh.gouv.qc.ca/role/RM14070.xml"},{"c":"14018","n":"Saint-Pascal","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":2760973,"u":"https://mamh.gouv.qc.ca/role/RM14018.xml"},{"c":"14060","n":"Saint-Philippe-de-Néri","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":864051,"u":"https://mamh.gouv.qc.ca/role/RM14060.xml"},{"c":"14025","n":"Sainte-Hélène-de-Kamouraska","r":"Bas-Saint-Laurent","m":"MRC Kamouraska","s":1020233,"u":"https://mamh.gouv.qc.ca/role/RM14025.xml"},{"c":"08080","n":"Baie-des-Sables","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":1073937,"u":"https://mamh.gouv.qc.ca/role/RM08080.xml"},{"c":"08015","n":"Grosses-Roches","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":707430,"u":"https://mamh.gouv.qc.ca/role/RM08015.xml"},{"c":"08005","n":"Les Méchins","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":1472937,"u":"https://mamh.gouv.qc.ca/role/RM08005.xml"},{"c":"08053","n":"Matane","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":7639843,"u":"https://mamh.gouv.qc.ca/role/RM08053.xml"},{"c":"08030","n":"Saint-Adelme","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":716106,"u":"https://mamh.gouv.qc.ca/role/RM08030.xml"},{"c":"08010","n":"Saint-Jean-de-Cherbourg","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":325572,"u":"https://mamh.gouv.qc.ca/role/RM08010.xml"},{"c":"08065","n":"Saint-Léandre","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":696845,"u":"https://mamh.gouv.qc.ca/role/RM08065.xml"},{"c":"08035","n":"Saint-René-de-Matane","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":1288185,"u":"https://mamh.gouv.qc.ca/role/RM08035.xml"},{"c":"08073","n":"Saint-Ulric","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":1900102,"u":"https://mamh.gouv.qc.ca/role/RM08073.xml"},{"c":"08023","n":"Sainte-Félicité","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":1202236,"u":"https://mamh.gouv.qc.ca/role/RM08023.xml"},{"c":"08040","n":"Sainte-Paule","r":"Bas-Saint-Laurent","m":"MRC La Matanie","s":500155,"u":"https://mamh.gouv.qc.ca/role/RM08040.xml"},{"c":"07025","n":"Albertville","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":607198,"u":"https://mamh.gouv.qc.ca/role/RM07025.xml"},{"c":"07047","n":"Amqui","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":4306548,"u":"https://mamh.gouv.qc.ca/role/RM07047.xml"},{"c":"07018","n":"Causapscal","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":2139520,"u":"https://mamh.gouv.qc.ca/role/RM07018.xml"},{"c":"07057","n":"Lac-au-Saumon","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":1285812,"u":"https://mamh.gouv.qc.ca/role/RM07057.xml"},{"c":"07065","n":"Saint-Alexandre-des-Lacs","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":489133,"u":"https://mamh.gouv.qc.ca/role/RM07065.xml"},{"c":"07090","n":"Saint-Cléophas","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":572640,"u":"https://mamh.gouv.qc.ca/role/RM07090.xml"},{"c":"07105","n":"Saint-Damase","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":706144,"u":"https://mamh.gouv.qc.ca/role/RM07105.xml"},{"c":"07030","n":"Saint-Léon-le-Grand","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":1183958,"u":"https://mamh.gouv.qc.ca/role/RM07030.xml"},{"c":"07095","n":"Saint-Moïse","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":911932,"u":"https://mamh.gouv.qc.ca/role/RM07095.xml"},{"c":"07100","n":"Saint-Noël","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":519970,"u":"https://mamh.gouv.qc.ca/role/RM07100.xml"},{"c":"07070","n":"Saint-Tharcisius","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":553572,"u":"https://mamh.gouv.qc.ca/role/RM07070.xml"},{"c":"07075","n":"Saint-Vianney","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":757189,"u":"https://mamh.gouv.qc.ca/role/RM07075.xml"},{"c":"07035","n":"Saint-Zénon-du-Lac-Humqui","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":868506,"u":"https://mamh.gouv.qc.ca/role/RM07035.xml"},{"c":"07010","n":"Sainte-Florence","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":566402,"u":"https://mamh.gouv.qc.ca/role/RM07010.xml"},{"c":"07040","n":"Sainte-Irène","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":1013367,"u":"https://mamh.gouv.qc.ca/role/RM07040.xml"},{"c":"07005","n":"Sainte-Marguerite-Marie","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":435142,"u":"https://mamh.gouv.qc.ca/role/RM07005.xml"},{"c":"07085","n":"Sayabec","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":1596663,"u":"https://mamh.gouv.qc.ca/role/RM07085.xml"},{"c":"07080","n":"Val-Brillant","r":"Bas-Saint-Laurent","m":"MRC La Matapédia","s":1208479,"u":"https://mamh.gouv.qc.ca/role/RM07080.xml"},{"c":"09060","n":"Grand-Métis","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":508837,"u":"https://donneesouvertes.affmunqc.net/role/RL09060_2026.xml"},{"c"'
    ':"09005","n":"La Rédemption","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":604492,"u":"https://donneesouvertes.affmunqc.net/role/RL09005_2026.xml"},{"c":"09015","n":"Les Hauteurs","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":764801,"u":"https://donneesouvertes.affmunqc.net/role/RL09015_2026.xml"},{"c":"09048","n":"Métis-sur-Mer","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":1069831,"u":"https://donneesouvertes.affmunqc.net/role/RL09048_2026.xml"},{"c":"09077","n":"Mont-Joli","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":3484961,"u":"https://donneesouvertes.affmunqc.net/role/RL09077_2026.xml"},{"c":"09040","n":"Padoue","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":455819,"u":"https://donneesouvertes.affmunqc.net/role/RL09040_2026.xml"},{"c":"09065","n":"Price","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":1009454,"u":"https://donneesouvertes.affmunqc.net/role/RL09065_2026.xml"},{"c":"09010","n":"Saint-Charles-Garnier","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":473017,"u":"https://donneesouvertes.affmunqc.net/role/RL09010_2026.xml"},{"c":"09030","n":"Saint-Donat","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":1350060,"u":"https://donneesouvertes.affmunqc.net/role/RL09030_2026.xml"},{"c":"09025","n":"Saint-Gabriel-de-Rimouski","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":1451142,"u":"https://donneesouvertes.affmunqc.net/role/RL09025_2026.xml"},{"c":"09070","n":"Saint-Joseph-de-Lepage","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":601806,"u":"https://donneesouvertes.affmunqc.net/role/RL09070_2026.xml"},{"c":"09055","n":"Saint-Octave-de-Métis","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":795804,"u":"https://donneesouvertes.affmunqc.net/role/RL09055_2026.xml"},{"c":"09035","n":"Sainte-Angèle-de-Mérici","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":1119807,"u":"https://donneesouvertes.affmunqc.net/role/RL09035_2026.xml"},{"c":"09085","n":"Sainte-Flavie","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":1215309,"u":"https://donneesouvertes.affmunqc.net/role/RL09085_2026.xml"},{"c":"09020","n":"Sainte-Jeanne-d\'Arc-de-la-Mitis","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":638851,"u":"https://donneesouvertes.affmunqc.net/role/RL09020_2026.xml"},{"c":"09092","n":"Sainte-Luce","r":"Bas-Saint-Laurent","m":"MRC La Mitis","s":2755712,"u":"https://donneesouvertes.affmunqc.net/role/RL09092_2026.xml"},{"c":"11045","n":"Notre-Dame-des-Neiges","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":1640032,"u":"https://mamh.gouv.qc.ca/role/RM11045.xml"},{"c":"11005","n":"Saint-Clément","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":654470,"u":"https://mamh.gouv.qc.ca/role/RM11005.xml"},{"c":"11035","n":"Saint-Éloi","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":524387,"u":"https://mamh.gouv.qc.ca/role/RM11035.xml"},{"c":"11010","n":"Saint-Jean-de-Dieu","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":1415825,"u":"https://mamh.gouv.qc.ca/role/RM11010.xml"},{"c":"11050","n":"Saint-Mathieu-de-Rioux","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":1287855,"u":"https://mamh.gouv.qc.ca/role/RM11050.xml"},{"c":"11025","n":"Saint-Médard","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":324362,"u":"https://mamh.gouv.qc.ca/role/RM11025.xml"},{"c":"11055","n":"Saint-Simon-de-Rimouski","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":884290,"u":"https://mamh.gouv.qc.ca/role/RM11055.xml"},{"c":"11030","n":"Sainte-Françoise","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":657452,"u":"https://mamh.gouv.qc.ca/role/RM11030.xml"},{"c":"11015","n":"Sainte-Rita","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":623405,"u":"https://mamh.gouv.qc.ca/role/RM11015.xml"},{"c":"11040","n":"Trois-Pistoles","r":"Bas-Saint-Laurent","m":"MRC Les Basques","s":1622444,"u":"https://mamh.gouv.qc.ca/role/RM11040.xml"},{"c":"10005","n":"Esprit-Saint","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":519261,"u":"https://mamh.gouv.qc.ca/role/RM10005.xml"},{"c":"10010","n":"La Trinité-des-Monts","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":530196,"u":"https://mamh.gouv.qc.ca/role/RM10010.xml"},{"c":"10043","n":"Rimouski","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":27950092,"u":"https://mamh.gouv.qc.ca/role/RM10043.xml"},{"c":"10030","n":"Saint-Anaclet-de-Lessard","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":2421823,"u":"https://mamh.gouv.qc.ca/role/RM10030.xml"},{"c":"10075","n":"Saint-Eugène-de-Ladrière","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":718575,"u":"https://mamh.gouv.qc.ca/role/RM10075.xml"},{"c":"10070","n":"Saint-Fabien","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":2473490,"u":"https://mamh.gouv.qc.ca/role/RM10070.xml"},{"c":"10025","n":"Saint-Marcellin","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":1001957,"u":"https://mamh.gouv.qc.ca/role/RM10025.xml"},{"c":"10015","n":"Saint-Narcisse-de-Rimouski","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":1715996,"u":"https://mamh.gouv.qc.ca/role/RM10015.xml"},{"c":"10060","n":"Saint-Valérien","r":"Bas-Saint-Laurent","m":"MRC Rimouski-Neigette","s":1440780,"u":"https://mamh.gouv.qc.ca/role/RM10060.xml"},{"c":"12057","n":"Cacouna","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":1892716,"u":"https://mamh.gouv.qc.ca/role/RM12057.xml"},{"c":"12043","n":"L\'Isle-Verte","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":1702730,"u":"https://mamh.gouv.qc.ca/role/RM12043.xml"},{"c":"12045","n":"Notre-Dame-des-Sept-Douleurs","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":275805,"u":"https://mamh.gouv.qc.ca/role/RM12045.xml"},{"c":"12080","n":"Notre-Dame-du-Portage","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":1412405,"u":"https://mamh.gouv.qc.ca/role/RM12080.xml"},{"c":"12072","n":"Rivière-du-Loup","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":11422240,"u":"https://donneesouvertes.affmunqc.net/role/RL12072_2026.xml"},{"c":"12015","n":"Saint-Antonin","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":3575194,"u":"https://mamh.gouv.qc.ca/role/RM12015.xml"},{"c":"12065","n":"Saint-Arsène","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":1210445,"u":"https://mamh.gouv.qc.ca/role/RM12065.xml"},{"c":"12005","n":"Saint-Cyprien","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":1182098,"u":"https://mamh.gouv.qc.ca/role/RM12005.xml"},{"c":"12030","n":"Saint-Épiphane","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":978027,"u":"https://mamh.gouv.qc.ca/role/RM12030.xml"},{"c":"12025","n":"Saint-François-Xavier-de-Viger","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":591668,"u":"https://mamh.gouv.qc.ca/role/RM12025.xml"},{"c":"12010","n":"Saint-Hubert-de-Rivière-du-Loup","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":2170975,"u":"https://mamh.gouv.qc.ca/role/RM12010.xml"},{"c":"12020","n":"Saint-Modeste","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":1345688,"u":"https://mamh.gouv.qc.ca/role/RM12020.xml"},{"c":"12035","n":"Saint-Paul-de-la-Croix","r":"Bas-Saint-Laurent","m":"MRC Rivière-du-Loup","s":644512,"u":"https://mamh.gouv.qc.ca/role/RM12035.xml"},{"c":"13045","n":"Auclair","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":653800,"u":"https://mamh.gouv.qc.ca/role/RM13045.xml"},{"c":"13055","n":"Biencourt","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":755319,"u":"https://mamh.gouv.qc.ca/role/RM13055.xml"},{"c":"13005","n":"Dégelis","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":2197743,"u":"https://mamh.gouv.qc.ca/role/RM13005.xml"},{"c":"13062","n":"Lac-des-Aigles","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":969570,"u":"https://mamh.gouv.qc.ca/role/RM13062.xml"},{"c":"13050","n":"Lejeune","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":543122,"u":"https://mamh.gouv.qc.ca/role/RM13050.xml"},{"c":"13015","n":"Packington","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":847353,"u":"https://mamh.gouv.qc.ca/role/RM13015.xml"},{"c":"13095","n":"Pohénégamook","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":2540167,"u":"https://mamh.gouv.qc.ca/role/RM13095.xml"},{"c":"13025","n":"Rivière-'
    'Bleue","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":1265971,"u":"https://mamh.gouv.qc.ca/role/RM13025.xml"},{"c":"13100","n":"Saint-Athanase","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":533288,"u":"https://mamh.gouv.qc.ca/role/RM13100.xml"},{"c":"13085","n":"Saint-Elzéar-de-Témiscouata","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":529019,"u":"https://mamh.gouv.qc.ca/role/RM13085.xml"},{"c":"13030","n":"Saint-Eusèbe","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":802253,"u":"https://mamh.gouv.qc.ca/role/RM13030.xml"},{"c":"13090","n":"Saint-Honoré-de-Témiscouata","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":1024504,"u":"https://mamh.gouv.qc.ca/role/RM13090.xml"},{"c":"13010","n":"Saint-Jean-de-la-Lande","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":597348,"u":"https://mamh.gouv.qc.ca/role/RM13010.xml"},{"c":"13040","n":"Saint-Juste-du-Lac","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":795001,"u":"https://mamh.gouv.qc.ca/role/RM13040.xml"},{"c":"13080","n":"Saint-Louis-du-Ha! Ha!","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":1054214,"u":"https://mamh.gouv.qc.ca/role/RM13080.xml"},{"c":"13020","n":"Saint-Marc-du-Lac-Long","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":776765,"u":"https://mamh.gouv.qc.ca/role/RM13020.xml"},{"c":"13065","n":"Saint-Michel-du-Squatec","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":1142583,"u":"https://mamh.gouv.qc.ca/role/RM13065.xml"},{"c":"13075","n":"Saint-Pierre-de-Lamy","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":409813,"u":"https://mamh.gouv.qc.ca/role/RM13075.xml"},{"c":"13073","n":"Témiscouata-sur-le-Lac","r":"Bas-Saint-Laurent","m":"MRC Témiscouata","s":4054238,"u":"https://mamh.gouv.qc.ca/role/RM13073.xml"},{"c":"23057","n":"L\'Ancienne-Lorette","r":"Capitale-Nationale","m":"","s":8923293,"u":"https://donneesouvertes.affmunqc.net/role/RL23057_2026.xml"},{"c":"23027","n":"Québec","r":"Capitale-Nationale","m":"","s":273232872,"u":"https://donneesouvertes.affmunqc.net/role/RL23027_2026.xml"},{"c":"23072","n":"Saint-Augustin-de-Desmaures","r":"Capitale-Nationale","m":"","s":13365452,"u":"https://donneesouvertes.affmunqc.net/role/RL23072_2026.xml"},{"c":"16013","n":"Baie-Saint-Paul","r":"Capitale-Nationale","m":"MRC Charlevoix","s":7081416,"u":"https://mamh.gouv.qc.ca/role/RM16013.xml"},{"c":"16023","n":"L\'Isle-aux-Coudres","r":"Capitale-Nationale","m":"MRC Charlevoix","s":1977794,"u":"https://mamh.gouv.qc.ca/role/RM16023.xml"},{"c":"16048","n":"Les Éboulements","r":"Capitale-Nationale","m":"MRC Charlevoix","s":2856954,"u":"https://mamh.gouv.qc.ca/role/RM16048.xml"},{"c":"16005","n":"Petite-Rivière-Saint-François","r":"Capitale-Nationale","m":"MRC Charlevoix","s":3424030,"u":"https://mamh.gouv.qc.ca/role/RM16005.xml"},{"c":"16050","n":"Saint-Hilarion","r":"Capitale-Nationale","m":"MRC Charlevoix","s":1487682,"u":"https://mamh.gouv.qc.ca/role/RM16050.xml"},{"c":"16055","n":"Saint-Urbain","r":"Capitale-Nationale","m":"MRC Charlevoix","s":1642448,"u":"https://mamh.gouv.qc.ca/role/RM16055.xml"},{"c":"15065","n":"Baie-Sainte-Catherine","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":385432,"u":"https://mamh.gouv.qc.ca/role/RM15065.xml"},{"c":"15035","n":"Clermont","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":2151133,"u":"https://mamh.gouv.qc.ca/role/RM15035.xml"},{"c":"15013","n":"La Malbaie","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":7617690,"u":"https://mamh.gouv.qc.ca/role/RM15013.xml"},{"c":"15025","n":"Notre-Dame-des-Monts","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":888397,"u":"https://mamh.gouv.qc.ca/role/RM15025.xml"},{"c":"15030","n":"Saint-Aimé-des-Lacs","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":1586089,"u":"https://mamh.gouv.qc.ca/role/RM15030.xml"},{"c":"15005","n":"Saint-Irénée","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":1051761,"u":"https://mamh.gouv.qc.ca/role/RM15005.xml"},{"c":"15058","n":"Saint-Siméon","r":"Capitale-Nationale","m":"MRC Charlevoix-Est","s":1410243,"u":"https://mamh.gouv.qc.ca/role/RM15058.xml"},{"c":"20005","n":"Saint-François-de-l\'Île-d\'Orléans","r":"Capitale-Nationale","m":"MRC L\'Île-d\'Orléans","s":941947,"u":"https://mamh.gouv.qc.ca/role/RM20005.xml"},{"c":"20015","n":"Saint-Jean-de-l\'Île-d\'Orléans","r":"Capitale-Nationale","m":"MRC L\'Île-d\'Orléans","s":1379491,"u":"https://mamh.gouv.qc.ca/role/RM20015.xml"},{"c":"20020","n":"Saint-Laurent-de-l\'Île-d\'Orléans","r":"Capitale-Nationale","m":"MRC L\'Île-d\'Orléans","s":1576179,"u":"https://mamh.gouv.qc.ca/role/RM20020.xml"},{"c":"20025","n":"Saint-Pierre-de-l\'Île-d\'Orléans","r":"Capitale-Nationale","m":"MRC L\'Île-d\'Orléans","s":1395361,"u":"https://mamh.gouv.qc.ca/role/RM20025.xml"},{"c":"20010","n":"Sainte-Famille-de-l\'Île-d\'Orléans","r":"Capitale-Nationale","m":"MRC L\'Île-d\'Orléans","s":935535,"u":"https://mamh.gouv.qc.ca/role/RM20010.xml"},{"c":"20030","n":"Sainte-Pétronille","r":"Capitale-Nationale","m":"MRC L\'Île-d\'Orléans","s":856757,"u":"https://mamh.gouv.qc.ca/role/RM20030.xml"},{"c":"21025","n":"Beaupré","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":4495834,"u":"https://mamh.gouv.qc.ca/role/RM21025.xml"},{"c":"21045","n":"Boischatel","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":4431790,"u":"https://mamh.gouv.qc.ca/role/RM21045.xml"},{"c":"21035","n":"Château-Richer","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":3174454,"u":"https://mamh.gouv.qc.ca/role/RM21035.xml"},{"c":"21040","n":"L\'Ange-Gardien","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":2388188,"u":"https://mamh.gouv.qc.ca/role/RM21040.xml"},{"c":"21010","n":"Saint-Ferréol-les-Neiges","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":4226193,"u":"https://mamh.gouv.qc.ca/role/RM21010.xml"},{"c":"21020","n":"Saint-Joachim","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":1014401,"u":"https://mamh.gouv.qc.ca/role/RM21020.xml"},{"c":"21015","n":"Saint-Louis-de-Gonzague-du-Cap-Tourmente","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":3100,"u":"https://donneesouvertes.affmunqc.net/role/RL21015_2026.xml"},{"c":"21005","n":"Saint-Tite-des-Caps","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":1602784,"u":"https://mamh.gouv.qc.ca/role/RM21005.xml"},{"c":"21030","n":"Sainte-Anne-de-Beaupré","r":"Capitale-Nationale","m":"MRC La Côte-de-Beaupré","s":2253739,"u":"https://donneesouvertes.affmunqc.net/role/RL21030_2026.xml"},{"c":"22010","n":"Fossambault-sur-le-Lac","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":2522092,"u":"https://mamh.gouv.qc.ca/role/RM22010.xml"},{"c":"22040","n":"Lac-Beauport","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":6016849,"u":"https://mamh.gouv.qc.ca/role/RM22040.xml"},{"c":"22030","n":"Lac-Delage","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":503773,"u":"https://mamh.gouv.qc.ca/role/RM22030.xml"},{"c":"22015","n":"Lac-Saint-Joseph","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":550174,"u":"https://mamh.gouv.qc.ca/role/RM22015.xml"},{"c":"22025","n":"Saint-Gabriel-de-Valcartier","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":2354519,"u":"https://mamh.gouv.qc.ca/role/RM22025.xml"},{"c":"22045","n":"Sainte-Brigitte-de-Laval","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":5936627,"u":"https://mamh.gouv.qc.ca/role/RM22045.xml"},{"c":"22005","n":"Sainte-Catherine-de-la-Jacques-Cartier","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":6297424,"u":"https://mamh.gouv.qc.ca/role/RM22005.xml"},{"c":"22020","n":"Shannon","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":3522632,"u":"https://mamh.gouv.qc.ca/role/RM22020.xml"},{"c":"22035","n":"Stoneham-et-Tewkesbury","r":"Capitale-Nationale","m":"MRC La Jacques-Cartier","s":8534498,"u":"https://mamh.gouv.qc.ca/role/RM22035.xml"},{"c":"34030","n":"Cap-Santé","r":"Capitale-Nationale","m":"MRC Portneuf","s":2865146,"u":"https://mamh.gouv.qc.ca/role/RM34030.xml"},{"c":"34058","n":"Deschambault-Grondines","r":"Capitale-Nationale","m":"MRC Portneuf","s":2'
    '725179,"u":"https://mamh.gouv.qc.ca/role/RM34058.xml"},{"c":"34025","n":"Donnacona","r":"Capitale-Nationale","m":"MRC Portneuf","s":4139704,"u":"https://mamh.gouv.qc.ca/role/RM34025.xml"},{"c":"34120","n":"Lac-Sergent","r":"Capitale-Nationale","m":"MRC Portneuf","s":737148,"u":"https://mamh.gouv.qc.ca/role/RM34120.xml"},{"c":"34007","n":"Neuville","r":"Capitale-Nationale","m":"MRC Portneuf","s":3559105,"u":"https://mamh.gouv.qc.ca/role/RM34007.xml"},{"c":"34017","n":"Pont-Rouge","r":"Capitale-Nationale","m":"MRC Portneuf","s":7434607,"u":"https://mamh.gouv.qc.ca/role/RM34017.xml"},{"c":"34048","n":"Portneuf","r":"Capitale-Nationale","m":"MRC Portneuf","s":2898271,"u":"https://mamh.gouv.qc.ca/role/RM34048.xml"},{"c":"34135","n":"Rivière-à-Pierre","r":"Capitale-Nationale","m":"MRC Portneuf","s":1471417,"u":"https://mamh.gouv.qc.ca/role/RM34135.xml"},{"c":"34097","n":"Saint-Alban","r":"Capitale-Nationale","m":"MRC Portneuf","s":2103845,"u":"https://mamh.gouv.qc.ca/role/RM34097.xml"},{"c":"34038","n":"Saint-Basile","r":"Capitale-Nationale","m":"MRC Portneuf","s":2772290,"u":"https://mamh.gouv.qc.ca/role/RM34038.xml"},{"c":"34078","n":"Saint-Casimir","r":"Capitale-Nationale","m":"MRC Portneuf","s":1562457,"u":"https://mamh.gouv.qc.ca/role/RM34078.xml"},{"c":"34060","n":"Saint-Gilbert","r":"Capitale-Nationale","m":"MRC Portneuf","s":464866,"u":"https://mamh.gouv.qc.ca/role/RM34060.xml"},{"c":"34115","n":"Saint-Léonard-de-Portneuf","r":"Capitale-Nationale","m":"MRC Portneuf","s":1595527,"u":"https://mamh.gouv.qc.ca/role/RM34115.xml"},{"c":"34065","n":"Saint-Marc-des-Carrières","r":"Capitale-Nationale","m":"MRC Portneuf","s":2021225,"u":"https://mamh.gouv.qc.ca/role/RM34065.xml"},{"c":"34128","n":"Saint-Raymond","r":"Capitale-Nationale","m":"MRC Portneuf","s":10521820,"u":"https://mamh.gouv.qc.ca/role/RM34128.xml"},{"c":"34085","n":"Saint-Thuribe","r":"Capitale-Nationale","m":"MRC Portneuf","s":652761,"u":"https://mamh.gouv.qc.ca/role/RM34085.xml"},{"c":"34090","n":"Saint-Ubalde","r":"Capitale-Nationale","m":"MRC Portneuf","s":2543601,"u":"https://mamh.gouv.qc.ca/role/RM34090.xml"},{"c":"34105","n":"Sainte-Christine-d\'Auvergne","r":"Capitale-Nationale","m":"MRC Portneuf","s":1748567,"u":"https://mamh.gouv.qc.ca/role/RM34105.xml"},{"c":"39030","n":"Chesterville","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1150798,"u":"https://mamh.gouv.qc.ca/role/RM39030.xml"},{"c":"39152","n":"Daveluyville","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1970138,"u":"https://mamh.gouv.qc.ca/role/RM39152.xml"},{"c":"39010","n":"Ham-Nord","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1114418,"u":"https://mamh.gouv.qc.ca/role/RM39010.xml"},{"c":"39097","n":"Kingsey Falls","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1457749,"u":"https://mamh.gouv.qc.ca/role/RM39097.xml"},{"c":"39165","n":"Maddington Falls","r":"Centre-du-Québec","m":"MRC Arthabaska","s":423955,"u":"https://mamh.gouv.qc.ca/role/RM39165.xml"},{"c":"39015","n":"Notre-Dame-de-Ham","r":"Centre-du-Québec","m":"MRC Arthabaska","s":491256,"u":"https://mamh.gouv.qc.ca/role/RM39015.xml"},{"c":"39085","n":"Saint-Albert","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1291378,"u":"https://mamh.gouv.qc.ca/role/RM39085.xml"},{"c":"39060","n":"Saint-Christophe-d\'Arthabaska","r":"Centre-du-Québec","m":"MRC Arthabaska","s":2259534,"u":"https://mamh.gouv.qc.ca/role/RM39060.xml"},{"c":"39170","n":"Saint-Louis-de-Blandford","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1216968,"u":"https://mamh.gouv.qc.ca/role/RM39170.xml"},{"c":"39043","n":"Saint-Norbert-d\'Arthabaska","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1345118,"u":"https://mamh.gouv.qc.ca/role/RM39043.xml"},{"c":"39020","n":"Saint-Rémi-de-Tingwick","r":"Centre-du-Québec","m":"MRC Arthabaska","s":795293,"u":"https://mamh.gouv.qc.ca/role/RM39020.xml"},{"c":"39145","n":"Saint-Rosaire","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1057573,"u":"https://mamh.gouv.qc.ca/role/RM39145.xml"},{"c":"39130","n":"Saint-Samuel","r":"Centre-du-Québec","m":"MRC Arthabaska","s":770909,"u":"https://mamh.gouv.qc.ca/role/RM39130.xml"},{"c":"39135","n":"Saint-Valère","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1362634,"u":"https://mamh.gouv.qc.ca/role/RM39135.xml"},{"c":"39117","n":"Sainte-Clotilde-de-Horton","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1880269,"u":"https://mamh.gouv.qc.ca/role/RM39117.xml"},{"c":"39090","n":"Sainte-Élizabeth-de-Warwick","r":"Centre-du-Québec","m":"MRC Arthabaska","s":443876,"u":"https://mamh.gouv.qc.ca/role/RM39090.xml"},{"c":"39035","n":"Sainte-Hélène-de-Chester","r":"Centre-du-Québec","m":"MRC Arthabaska","s":702605,"u":"https://mamh.gouv.qc.ca/role/RM39035.xml"},{"c":"39105","n":"Sainte-Séraphine","r":"Centre-du-Québec","m":"MRC Arthabaska","s":602831,"u":"https://mamh.gouv.qc.ca/role/RM39105.xml"},{"c":"39005","n":"Saints-Martyrs-Canadiens","r":"Centre-du-Québec","m":"MRC Arthabaska","s":743435,"u":"https://mamh.gouv.qc.ca/role/RM39005.xml"},{"c":"39025","n":"Tingwick","r":"Centre-du-Québec","m":"MRC Arthabaska","s":1792698,"u":"https://mamh.gouv.qc.ca/role/RM39025.xml"},{"c":"39062","n":"Victoriaville","r":"Centre-du-Québec","m":"MRC Arthabaska","s":25446125,"u":"https://donneesouvertes.affmunqc.net/role/RL39062_2026.xml"},{"c":"39077","n":"Warwick","r":"Centre-du-Québec","m":"MRC Arthabaska","s":3322064,"u":"https://donneesouvertes.affmunqc.net/role/RL39077_2026.xml"},{"c":"38010","n":"Bécancour","r":"Centre-du-Québec","m":"MRC Bécancour","s":13256312,"u":"https://mamh.gouv.qc.ca/role/RM38010.xml"},{"c":"38070","n":"Deschaillons-sur-Saint-Laurent","r":"Centre-du-Québec","m":"MRC Bécancour","s":1293501,"u":"https://mamh.gouv.qc.ca/role/RM38070.xml"},{"c":"38047","n":"Fortierville","r":"Centre-du-Québec","m":"MRC Bécancour","s":913386,"u":"https://mamh.gouv.qc.ca/role/RM38047.xml"},{"c":"38020","n":"Lemieux","r":"Centre-du-Québec","m":"MRC Bécancour","s":439570,"u":"https://mamh.gouv.qc.ca/role/RM38020.xml"},{"c":"38028","n":"Manseau","r":"Centre-du-Québec","m":"MRC Bécancour","s":1027766,"u":"https://mamh.gouv.qc.ca/role/RM38028.xml"},{"c":"38055","n":"Parisville","r":"Centre-du-Québec","m":"MRC Bécancour","s":729675,"u":"https://mamh.gouv.qc.ca/role/RM38055.xml"},{"c":"38065","n":"Saint-Pierre-les-Becquets","r":"Centre-du-Québec","m":"MRC Bécancour","s":1370273,"u":"https://mamh.gouv.qc.ca/role/RM38065.xml"},{"c":"38005","n":"Saint-Sylvère","r":"Centre-du-Québec","m":"MRC Bécancour","s":1054154,"u":"https://mamh.gouv.qc.ca/role/RM38005.xml"},{"c":"38060","n":"Sainte-Cécile-de-Lévrard","r":"Centre-du-Québec","m":"MRC Bécancour","s":636861,"u":"https://mamh.gouv.qc.ca/role/RM38060.xml"},{"c":"38035","n":"Sainte-Françoise","r":"Centre-du-Québec","m":"MRC Bécancour","s":697944,"u":"https://mamh.gouv.qc.ca/role/RM38035.xml"},{"c":"38015","n":"Sainte-Marie-de-Blandford","r":"Centre-du-Québec","m":"MRC Bécancour","s":806693,"u":"https://mamh.gouv.qc.ca/role/RM38015.xml"},{"c":"38040","n":"Sainte-Sophie-de-Lévrard","r":"Centre-du-Québec","m":"MRC Bécancour","s":1191820,"u":"https://mamh.gouv.qc.ca/role/RM38040.xml"},{"c":"49058","n":"Drummondville","r":"Centre-du-Québec","m":"MRC Drummond","s":40543407,"u":"https://mamh.gouv.qc.ca/role/RM49058.xml"},{"c":"49015","n":"Durham-Sud","r":"Centre-du-Québec","m":"MRC Drummond","s":972944,"u":"https://mamh.gouv.qc.ca/role/RM49015.xml"},{"c":"49025","n":"L\'Avenir","r":"Centre-du-Québec","m":"MRC Drummond","s":1472272,"u":"https://mamh.gouv.qc.ca/role/RM49025.xml"},{"c":"49020","n":"Lefebvre","r":"Centre-du-Québec","m":"MRC Drummond","s":852970,"u":"https://mamh.gouv.qc.ca/role/RM49020.xml"},{"c":"49075","n":"Notre-Dame-du-Bon-Conseil","r":"Centre-du-Québec","m":"MRC Drummond","s":1074590,"u":"https://mamh.gouv.qc.ca/role/RM49075.xml"},{"c":"49080","n":"Notre-Dame-du-Bon-Conseil","r":"Centre-du-Québec","m":"MRC Drummond","s":1063981,"u":"https://mamh.gouv.qc.ca/role/RM49080.xml"},{"c":"49125","n":"Saint-Bonaventure","r":"Centre-du-Québec","m":"MRC Drummond","s":1222231,"u":"https://mamh.gouv.qc'
    '.ca/role/RM49125.xml"},{"c":"49070","n":"Saint-Cyrille-de-Wendover","r":"Centre-du-Québec","m":"MRC Drummond","s":3458656,"u":"https://mamh.gouv.qc.ca/role/RM49070.xml"},{"c":"49100","n":"Saint-Edmond-de-Grantham","r":"Centre-du-Québec","m":"MRC Drummond","s":763121,"u":"https://mamh.gouv.qc.ca/role/RM49100.xml"},{"c":"49105","n":"Saint-Eugène","r":"Centre-du-Québec","m":"MRC Drummond","s":1486807,"u":"https://mamh.gouv.qc.ca/role/RM49105.xml"},{"c":"49005","n":"Saint-Félix-de-Kingsey","r":"Centre-du-Québec","m":"MRC Drummond","s":1740054,"u":"https://mamh.gouv.qc.ca/role/RM49005.xml"},{"c":"49048","n":"Saint-Germain-de-Grantham","r":"Centre-du-Québec","m":"MRC Drummond","s":3433705,"u":"https://mamh.gouv.qc.ca/role/RM49048.xml"},{"c":"49113","n":"Saint-Guillaume","r":"Centre-du-Québec","m":"MRC Drummond","s":1575465,"u":"https://mamh.gouv.qc.ca/role/RM49113.xml"},{"c":"49030","n":"Saint-Lucien","r":"Centre-du-Québec","m":"MRC Drummond","s":2134001,"u":"https://mamh.gouv.qc.ca/role/RM49030.xml"},{"c":"49095","n":"Saint-Majorique-de-Grantham","r":"Centre-du-Québec","m":"MRC Drummond","s":1044780,"u":"https://mamh.gouv.qc.ca/role/RM49095.xml"},{"c":"49130","n":"Saint-Pie-de-Guire","r":"Centre-du-Québec","m":"MRC Drummond","s":761660,"u":"https://mamh.gouv.qc.ca/role/RM49130.xml"},{"c":"49085","n":"Sainte-Brigitte-des-Saults","r":"Centre-du-Québec","m":"MRC Drummond","s":864469,"u":"https://mamh.gouv.qc.ca/role/RM49085.xml"},{"c":"49040","n":"Wickham","r":"Centre-du-Québec","m":"MRC Drummond","s":2080627,"u":"https://mamh.gouv.qc.ca/role/RM49040.xml"},{"c":"32058","n":"Inverness","r":"Centre-du-Québec","m":"MRC L\'Érable","s":1894589,"u":"https://mamh.gouv.qc.ca/role/RM32058.xml"},{"c":"32072","n":"Laurierville","r":"Centre-du-Québec","m":"MRC L\'Érable","s":1479705,"u":"https://mamh.gouv.qc.ca/role/RM32072.xml"},{"c":"32065","n":"Lyster","r":"Centre-du-Québec","m":"MRC L\'Érable","s":1825958,"u":"https://mamh.gouv.qc.ca/role/RM32065.xml"},{"c":"32080","n":"Notre-Dame-de-Lourdes","r":"Centre-du-Québec","m":"MRC L\'Érable","s":818738,"u":"https://mamh.gouv.qc.ca/role/RM32080.xml"},{"c":"32043","n":"Plessisville","r":"Centre-du-Québec","m":"MRC L\'Érable","s":5890861,"u":"https://mamh.gouv.qc.ca/role/RM32043.xml"},{"c":"32033","n":"Princeville","r":"Centre-du-Québec","m":"MRC L\'Érable","s":4513398,"u":"https://mamh.gouv.qc.ca/role/RM32033.xml"},{"c":"32013","n":"Saint-Ferdinand","r":"Centre-du-Québec","m":"MRC L\'Érable","s":2659249,"u":"https://mamh.gouv.qc.ca/role/RM32013.xml"},{"c":"32050","n":"Saint-Pierre-Baptiste","r":"Centre-du-Québec","m":"MRC L\'Érable","s":1054243,"u":"https://mamh.gouv.qc.ca/role/RM32050.xml"},{"c":"32023","n":"Sainte-Sophie-d\'Halifax","r":"Centre-du-Québec","m":"MRC L\'Érable","s":963024,"u":"https://mamh.gouv.qc.ca/role/RM32023.xml"},{"c":"32085","n":"Villeroy","r":"Centre-du-Québec","m":"MRC L\'Érable","s":665212,"u":"https://mamh.gouv.qc.ca/role/RM32085.xml"},{"c":"50013","n":"Aston-Jonction","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":422518,"u":"https://mamh.gouv.qc.ca/role/RM50013.xml"},{"c":"50100","n":"Baie-du-Febvre","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":1244705,"u":"https://mamh.gouv.qc.ca/role/RM50100.xml"},{"c":"50065","n":"Grand-Saint-Esprit","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":511904,"u":"https://mamh.gouv.qc.ca/role/RM50065.xml"},{"c":"50085","n":"La Visitation-de-Yamaska","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":709542,"u":"https://mamh.gouv.qc.ca/role/RM50085.xml"},{"c":"50072","n":"Nicolet","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":5594478,"u":"https://mamh.gouv.qc.ca/role/RM50072.xml"},{"c":"50113","n":"Pierreville","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":2552584,"u":"https://mamh.gouv.qc.ca/role/RM50113.xml"},{"c":"50030","n":"Saint-Célestin","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":482321,"u":"https://mamh.gouv.qc.ca/role/RM50030.xml"},{"c":"50035","n":"Saint-Célestin","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":936961,"u":"https://mamh.gouv.qc.ca/role/RM50035.xml"},{"c":"50095","n":"Saint-Elphège","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":451415,"u":"https://mamh.gouv.qc.ca/role/RM50095.xml"},{"c":"50128","n":"Saint-François-du-Lac","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":2432741,"u":"https://mamh.gouv.qc.ca/role/RM50128.xml"},{"c":"50042","n":"Saint-Léonard-d\'Aston","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":2208621,"u":"https://mamh.gouv.qc.ca/role/RM50042.xml"},{"c":"50023","n":"Saint-Wenceslas","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":1347952,"u":"https://mamh.gouv.qc.ca/role/RM50023.xml"},{"c":"50090","n":"Saint-Zéphirin-de-Courval","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":1106272,"u":"https://mamh.gouv.qc.ca/role/RM50090.xml"},{"c":"50005","n":"Sainte-Eulalie","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":1223075,"u":"https://mamh.gouv.qc.ca/role/RM50005.xml"},{"c":"50057","n":"Sainte-Monique","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":749932,"u":"https://mamh.gouv.qc.ca/role/RM50057.xml"},{"c":"50050","n":"Sainte-Perpétue","r":"Centre-du-Québec","m":"MRC Nicolet-Yamaska","s":1159001,"u":"https://mamh.gouv.qc.ca/role/RM50050.xml"},{"c":"25213","n":"Lévis","r":"Chaudière-Appalaches","m":"","s":83160839,"u":"https://mamh.gouv.qc.ca/role/RM25213.xml"},{"c":"27028","n":"Beauceville","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":4938992,"u":"https://mamh.gouv.qc.ca/role/RM27028.xml"},{"c":"27015","n":"Saint-Alfred","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":816786,"u":"https://mamh.gouv.qc.ca/role/RM27015.xml"},{"c":"27065","n":"Saint-Frédéric","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":1285511,"u":"https://mamh.gouv.qc.ca/role/RM27065.xml"},{"c":"27043","n":"Saint-Joseph-de-Beauce","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":3589684,"u":"https://mamh.gouv.qc.ca/role/RM27043.xml"},{"c":"27050","n":"Saint-Joseph-des-Érables","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":593545,"u":"https://donneesouvertes.affmunqc.net/role/RL27050_2026.xml"},{"c":"27055","n":"Saint-Jules","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":921596,"u":"https://donneesouvertes.affmunqc.net/role/RL27055_2026.xml"},{"c":"27035","n":"Saint-Odilon-de-Cranbourne","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":1566953,"u":"https://mamh.gouv.qc.ca/role/RM27035.xml"},{"c":"27070","n":"Saint-Séverin","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":747228,"u":"https://mamh.gouv.qc.ca/role/RM27070.xml"},{"c":"27008","n":"Saint-Victor","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":2941015,"u":"https://donneesouvertes.affmunqc.net/role/RL27008_2026.xml"},{"c":"27060","n":"Tring-Jonction","r":"Chaudière-Appalaches","m":"MRC Beauce-Centre","s":1243449,"u":"https://donneesouvertes.affmunqc.net/role/RL27060_2026.xml"},{"c":"29027","n":"Courcelles--Saint-Évariste","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":2203384,"u":"https://mamh.gouv.qc.ca/role/RM29027.xml"},{"c":"29030","n":"La Guadeloupe","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1277500,"u":"https://mamh.gouv.qc.ca/role/RM29030.xml"},{"c":"29095","n":"Lac-Poulin","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":275925,"u":"https://mamh.gouv.qc.ca/role/RM29095.xml"},{"c":"29120","n":"Notre-Dame-des-Pins","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1274312,"u":"https://mamh.gouv.qc.ca/role/RM29120.xml"},{"c":"29100","n":"Saint-Benoît-Labre","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1983693,"u":"https://mamh.gouv.qc.ca/role/RM29100.xml"},{"c":"29057","n":"Saint-Côme--Linière","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":2974495,"u":"https://mamh.gouv.qc.ca/role/RM29057.xml"},{"c":"29112","n":"Saint-Éphrem-de-Beauce","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":2379956,"u":"https://mamh.gouv.qc.ca/role/RM29112.xml"},{"c":"29013","n":"Saint-Gédéon-de-Beauce","r"'
    ':"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1833037,"u":"https://mamh.gouv.qc.ca/role/RM29013.xml"},{"c":"29073","n":"Saint-Georges","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":19119212,"u":"https://donneesouvertes.affmunqc.net/role/RL29073_2026.xml"},{"c":"29020","n":"Saint-Hilaire-de-Dorset","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":295996,"u":"https://mamh.gouv.qc.ca/role/RM29020.xml"},{"c":"29038","n":"Saint-Honoré-de-Shenley","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1843428,"u":"https://mamh.gouv.qc.ca/role/RM29038.xml"},{"c":"29045","n":"Saint-Martin","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":2258689,"u":"https://mamh.gouv.qc.ca/role/RM29045.xml"},{"c":"29065","n":"Saint-Philibert","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":600818,"u":"https://mamh.gouv.qc.ca/role/RM29065.xml"},{"c":"29050","n":"Saint-René","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1128913,"u":"https://mamh.gouv.qc.ca/role/RM29050.xml"},{"c":"29125","n":"Saint-Simon-les-Mines","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":789587,"u":"https://mamh.gouv.qc.ca/role/RM29125.xml"},{"c":"29005","n":"Saint-Théophile","r":"Chaudière-Appalaches","m":"MRC Beauce-Sartigan","s":1296136,"u":"https://mamh.gouv.qc.ca/role/RM29005.xml"},{"c":"19037","n":"Armagh","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1429844,"u":"https://mamh.gouv.qc.ca/role/RM19037.xml"},{"c":"19105","n":"Beaumont","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":2093873,"u":"https://mamh.gouv.qc.ca/role/RM19105.xml"},{"c":"19070","n":"Honfleur","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":849916,"u":"https://mamh.gouv.qc.ca/role/RM19070.xml"},{"c":"19090","n":"La Durantaye","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":809309,"u":"https://mamh.gouv.qc.ca/role/RM19090.xml"},{"c":"19010","n":"Notre-Dame-Auxiliatrice-de-Buckland","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1257717,"u":"https://mamh.gouv.qc.ca/role/RM19010.xml"},{"c":"19062","n":"Saint-Anselme","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":2609944,"u":"https://mamh.gouv.qc.ca/role/RM19062.xml"},{"c":"19097","n":"Saint-Charles-de-Bellechasse","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1967530,"u":"https://mamh.gouv.qc.ca/role/RM19097.xml"},{"c":"19030","n":"Saint-Damien-de-Buckland","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1398089,"u":"https://mamh.gouv.qc.ca/role/RM19030.xml"},{"c":"19075","n":"Saint-Gervais","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1678549,"u":"https://mamh.gouv.qc.ca/role/RM19075.xml"},{"c":"19068","n":"Saint-Henri","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":3390781,"u":"https://mamh.gouv.qc.ca/role/RM19068.xml"},{"c":"19050","n":"Saint-Lazare-de-Bellechasse","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1218479,"u":"https://mamh.gouv.qc.ca/role/RM19050.xml"},{"c":"19020","n":"Saint-Léon-de-Standon","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1544282,"u":"https://mamh.gouv.qc.ca/role/RM19020.xml"},{"c":"19025","n":"Saint-Malachie","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1692370,"u":"https://mamh.gouv.qc.ca/role/RM19025.xml"},{"c":"19110","n":"Saint-Michel-de-Bellechasse","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1459274,"u":"https://mamh.gouv.qc.ca/role/RM19110.xml"},{"c":"19015","n":"Saint-Nazaire-de-Dorchester","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":516838,"u":"https://mamh.gouv.qc.ca/role/RM19015.xml"},{"c":"19045","n":"Saint-Nérée-de-Bellechasse","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1004540,"u":"https://mamh.gouv.qc.ca/role/RM19045.xml"},{"c":"19005","n":"Saint-Philémon","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1438322,"u":"https://mamh.gouv.qc.ca/role/RM19005.xml"},{"c":"19082","n":"Saint-Raphaël","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":2194313,"u":"https://mamh.gouv.qc.ca/role/RM19082.xml"},{"c":"19117","n":"Saint-Vallier","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":1021556,"u":"https://mamh.gouv.qc.ca/role/RM19117.xml"},{"c":"19055","n":"Sainte-Claire","r":"Chaudière-Appalaches","m":"MRC Bellechasse","s":2610097,"u":"https://mamh.gouv.qc.ca/role/RM19055.xml"},{"c":"17078","n":"L\'Islet","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":3763762,"u":"https://mamh.gouv.qc.ca/role/RM17078.xml"},{"c":"17015","n":"Saint-Adalbert","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1264969,"u":"https://mamh.gouv.qc.ca/role/RM17015.xml"},{"c":"17055","n":"Saint-Aubert","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":2249641,"u":"https://mamh.gouv.qc.ca/role/RM17055.xml"},{"c":"17045","n":"Saint-Cyrille-de-Lessard","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1834167,"u":"https://mamh.gouv.qc.ca/role/RM17045.xml"},{"c":"17040","n":"Saint-Damase-de-L\'Islet","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1282134,"u":"https://mamh.gouv.qc.ca/role/RM17040.xml"},{"c":"17070","n":"Saint-Jean-Port-Joli","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":2945075,"u":"https://mamh.gouv.qc.ca/role/RM17070.xml"},{"c":"17020","n":"Saint-Marcel","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1065995,"u":"https://mamh.gouv.qc.ca/role/RM17020.xml"},{"c":"17005","n":"Saint-Omer","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":710400,"u":"https://mamh.gouv.qc.ca/role/RM17005.xml"},{"c":"17010","n":"Saint-Pamphile","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":2190552,"u":"https://mamh.gouv.qc.ca/role/RM17010.xml"},{"c":"17065","n":"Saint-Roch-des-Aulnaies","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1200215,"u":"https://mamh.gouv.qc.ca/role/RM17065.xml"},{"c":"17025","n":"Sainte-Félicité","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":634162,"u":"https://mamh.gouv.qc.ca/role/RM17025.xml"},{"c":"17060","n":"Sainte-Louise","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1185652,"u":"https://mamh.gouv.qc.ca/role/RM17060.xml"},{"c":"17030","n":"Sainte-Perpétue","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":1910692,"u":"https://mamh.gouv.qc.ca/role/RM17030.xml"},{"c":"17035","n":"Tourville","r":"Chaudière-Appalaches","m":"MRC L\'Islet","s":776612,"u":"https://mamh.gouv.qc.ca/role/RM17035.xml"},{"c":"26005","n":"Frampton","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":1845354,"u":"https://mamh.gouv.qc.ca/role/RM26005.xml"},{"c":"26055","n":"Saint-Bernard","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":2118752,"u":"https://mamh.gouv.qc.ca/role/RM26055.xml"},{"c":"26022","n":"Saint-Elzéar","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":2124386,"u":"https://mamh.gouv.qc.ca/role/RM26022.xml"},{"c":"26063","n":"Saint-Isidore","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":2651672,"u":"https://mamh.gouv.qc.ca/role/RM26063.xml"},{"c":"26070","n":"Saint-Lambert-de-Lauzon","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":4299319,"u":"https://mamh.gouv.qc.ca/role/RM26070.xml"},{"c":"26040","n":"Sainte-Hénédine","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":1104245,"u":"https://mamh.gouv.qc.ca/role/RM26040.xml"},{"c":"26035","n":"Sainte-Marguerite","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":1398235,"u":"https://mamh.gouv.qc.ca/role/RM26035.xml"},{"c":"26030","n":"Sainte-Marie","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":7078123,"u":"https://mamh.gouv.qc.ca/role/RM26030.xml"},{"c":"26010","n":"Saints-Anges","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":1261030,"u":"https://mamh.gouv.qc.ca/role/RM26010.xml"},{"c":"26048","n":"Scott","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":1902131,"u":"https://mamh.gouv.qc.ca/role/RM26048.xml"},{"c":"26015","n":"Vallée-Jonction","r":"Chaudière-Appalaches","m":"MRC La Nouvelle-Beauce","s":1378136,"u":"https://mamh.gouv.qc.ca/role/RM26015.xml"},{"c":"31056","n":"Adstock","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":5018989,"u":"https://mamh.gouv.qc.ca/role/RM31056.xml"},{"c":"3100'
    '8","n":"Beaulac-Garthby","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":2099487,"u":"https://mamh.gouv.qc.ca/role/RM31008.xml"},{"c":"31015","n":"Disraeli","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1734060,"u":"https://mamh.gouv.qc.ca/role/RM31015.xml"},{"c":"31020","n":"Disraeli","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1722832,"u":"https://mamh.gouv.qc.ca/role/RM31020.xml"},{"c":"31122","n":"East Broughton","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1526829,"u":"https://mamh.gouv.qc.ca/role/RM31122.xml"},{"c":"31040","n":"Irlande","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1202988,"u":"https://mamh.gouv.qc.ca/role/RM31040.xml"},{"c":"31105","n":"Kinnear\'s Mills","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":967993,"u":"https://mamh.gouv.qc.ca/role/RM31105.xml"},{"c":"31130","n":"Sacré-Coeur-de-Jésus","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1146296,"u":"https://mamh.gouv.qc.ca/role/RM31130.xml"},{"c":"31095","n":"Saint-Adrien-d\'Irlande","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":635888,"u":"https://mamh.gouv.qc.ca/role/RM31095.xml"},{"c":"31030","n":"Saint-Fortunat","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":599268,"u":"https://mamh.gouv.qc.ca/role/RM31030.xml"},{"c":"31140","n":"Saint-Jacques-de-Leeds","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1062714,"u":"https://mamh.gouv.qc.ca/role/RM31140.xml"},{"c":"31025","n":"Saint-Jacques-le-Majeur-de-Wolfestown","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":446115,"u":"https://mamh.gouv.qc.ca/role/RM31025.xml"},{"c":"31100","n":"Saint-Jean-de-Brébeuf","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":770118,"u":"https://mamh.gouv.qc.ca/role/RM31100.xml"},{"c":"31045","n":"Saint-Joseph-de-Coleraine","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":2230353,"u":"https://mamh.gouv.qc.ca/role/RM31045.xml"},{"c":"31035","n":"Saint-Julien","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":754751,"u":"https://mamh.gouv.qc.ca/role/RM31035.xml"},{"c":"31135","n":"Saint-Pierre-de-Broughton","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1671281,"u":"https://mamh.gouv.qc.ca/role/RM31135.xml"},{"c":"31060","n":"Sainte-Clotilde-de-Beauce","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":887865,"u":"https://mamh.gouv.qc.ca/role/RM31060.xml"},{"c":"31050","n":"Sainte-Praxède","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":1003486,"u":"https://mamh.gouv.qc.ca/role/RM31050.xml"},{"c":"31084","n":"Thetford Mines","r":"Chaudière-Appalaches","m":"MRC Les Appalaches","s":16540148,"u":"https://donneesouvertes.affmunqc.net/role/RL31084_2026.xml"},{"c":"28053","n":"Lac-Etchemin","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":3300428,"u":"https://mamh.gouv.qc.ca/role/RM28053.xml"},{"c":"28025","n":"Saint-Benjamin","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1196433,"u":"https://mamh.gouv.qc.ca/role/RM28025.xml"},{"c":"28070","n":"Saint-Camille-de-Lellis","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1056475,"u":"https://mamh.gouv.qc.ca/role/RM28070.xml"},{"c":"28040","n":"Saint-Cyprien","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":726496,"u":"https://mamh.gouv.qc.ca/role/RM28040.xml"},{"c":"28035","n":"Saint-Louis-de-Gonzague","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":729824,"u":"https://mamh.gouv.qc.ca/role/RM28035.xml"},{"c":"28060","n":"Saint-Luc-de-Bellechasse","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1001895,"u":"https://mamh.gouv.qc.ca/role/RM28060.xml"},{"c":"28075","n":"Saint-Magloire","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1262018,"u":"https://mamh.gouv.qc.ca/role/RM28075.xml"},{"c":"28020","n":"Saint-Prosper","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":2524950,"u":"https://mamh.gouv.qc.ca/role/RM28020.xml"},{"c":"28005","n":"Saint-Zacharie","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1821689,"u":"https://mamh.gouv.qc.ca/role/RM28005.xml"},{"c":"28015","n":"Sainte-Aurélie","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1231241,"u":"https://mamh.gouv.qc.ca/role/RM28015.xml"},{"c":"28045","n":"Sainte-Justine","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":1369063,"u":"https://mamh.gouv.qc.ca/role/RM28045.xml"},{"c":"28030","n":"Sainte-Rose-de-Watford","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":918765,"u":"https://mamh.gouv.qc.ca/role/RM28030.xml"},{"c":"28065","n":"Sainte-Sabine","r":"Chaudière-Appalaches","m":"MRC Les Etchemins","s":649183,"u":"https://mamh.gouv.qc.ca/role/RM28065.xml"},{"c":"33040","n":"Dosquet","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":971615,"u":"https://mamh.gouv.qc.ca/role/RM33040.xml"},{"c":"33060","n":"Laurier-Station","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1707421,"u":"https://mamh.gouv.qc.ca/role/RM33060.xml"},{"c":"33123","n":"Leclercville","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":874256,"u":"https://mamh.gouv.qc.ca/role/RM33123.xml"},{"c":"33115","n":"Lotbinière","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1399250,"u":"https://mamh.gouv.qc.ca/role/RM33115.xml"},{"c":"33085","n":"Notre-Dame-du-Sacré-Coeur-d\'Issoudun","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1154462,"u":"https://mamh.gouv.qc.ca/role/RM33085.xml"},{"c":"33045","n":"Saint-Agapit","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":3276289,"u":"https://mamh.gouv.qc.ca/role/RM33045.xml"},{"c":"33095","n":"Saint-Antoine-de-Tilly","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1758593,"u":"https://mamh.gouv.qc.ca/role/RM33095.xml"},{"c":"33090","n":"Saint-Apollinaire","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":5757266,"u":"https://mamh.gouv.qc.ca/role/RM33090.xml"},{"c":"33080","n":"Saint-Édouard-de-Lotbinière","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1473823,"u":"https://mamh.gouv.qc.ca/role/RM33080.xml"},{"c":"33052","n":"Saint-Flavien","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1428028,"u":"https://mamh.gouv.qc.ca/role/RM33052.xml"},{"c":"33035","n":"Saint-Gilles","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":2546719,"u":"https://mamh.gouv.qc.ca/role/RM33035.xml"},{"c":"33065","n":"Saint-Janvier-de-Joly","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1122101,"u":"https://mamh.gouv.qc.ca/role/RM33065.xml"},{"c":"33030","n":"Saint-Narcisse-de-Beaurivage","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1275487,"u":"https://mamh.gouv.qc.ca/role/RM33030.xml"},{"c":"33025","n":"Saint-Patrice-de-Beaurivage","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1415767,"u":"https://mamh.gouv.qc.ca/role/RM33025.xml"},{"c":"33007","n":"Saint-Sylvestre","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1837932,"u":"https://mamh.gouv.qc.ca/role/RM33007.xml"},{"c":"33017","n":"Sainte-Agathe-de-Lotbinière","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1584188,"u":"https://mamh.gouv.qc.ca/role/RM33017.xml"},{"c":"33102","n":"Sainte-Croix","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":2235453,"u":"https://mamh.gouv.qc.ca/role/RM33102.xml"},{"c":"33070","n":"Val-Alain","r":"Chaudière-Appalaches","m":"MRC Lotbinière","s":1114383,"u":"https://mamh.gouv.qc.ca/role/RM33070.xml"},{"c":"18065","n":"Berthier-sur-Mer","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":1368250,"u":"https://mamh.gouv.qc.ca/role/RM18065.xml"},{"c":"18045","n":"Cap-Saint-Ignace","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":3001028,"u":"https://mamh.gouv.qc.ca/role/RM18045.xml"},{"c":"18010","n":"Lac-Frontière","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":389899,"u":"https://mamh.gouv.qc.ca/role/RM18010.xml"},{"c":"18050","n":"Montmagny","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":6152785,"u":"https://mamh.gouv.qc.ca/role/RM18050.xml"},{"c":"18040","n":"Notre-Dame-du-Rosaire","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":711642,"u":"https://mamh.gouv.qc.ca/role/RM18040.xml"},{"c":"18070","n":"Saint-Antoine-de-l\'Isle-aux-Grues","r":"Ch'
    'audière-Appalaches","m":"MRC Montmagny","s":365053,"u":"https://mamh.gouv.qc.ca/role/RM18070.xml"},{"c":"18015","n":"Saint-Fabien-de-Panet","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":1452369,"u":"https://mamh.gouv.qc.ca/role/RM18015.xml"},{"c":"18060","n":"Saint-François-de-la-Rivière-du-Sud","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":1535834,"u":"https://mamh.gouv.qc.ca/role/RM18060.xml"},{"c":"18005","n":"Saint-Just-de-Bretenières","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":857293,"u":"https://mamh.gouv.qc.ca/role/RM18005.xml"},{"c":"18030","n":"Saint-Paul-de-Montminy","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":1159532,"u":"https://mamh.gouv.qc.ca/role/RM18030.xml"},{"c":"18055","n":"Saint-Pierre-de-la-Rivière-du-Sud","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":1171255,"u":"https://mamh.gouv.qc.ca/role/RM18055.xml"},{"c":"18025","n":"Sainte-Apolline-de-Patton","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":1060047,"u":"https://mamh.gouv.qc.ca/role/RM18025.xml"},{"c":"18035","n":"Sainte-Euphémie-sur-Rivière-du-Sud","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":637199,"u":"https://mamh.gouv.qc.ca/role/RM18035.xml"},{"c":"18020","n":"Sainte-Lucie-de-Beauregard","r":"Chaudière-Appalaches","m":"MRC Montmagny","s":501007,"u":"https://mamh.gouv.qc.ca/role/RM18020.xml"},{"c":"97035","n":"Fermont","r":"Côte-Nord","m":"MRC Caniapiscau","s":2149815,"u":"https://donneesouvertes.affmunqc.net/role/RL97035_2026.xml"},{"c":"97040","n":"Schefferville","r":"Côte-Nord","m":"MRC Caniapiscau","s":595183,"u":"https://donneesouvertes.affmunqc.net/role/RL97040_2026.xml"},{"c":"95050","n":"Colombier","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":1150704,"u":"https://mamh.gouv.qc.ca/role/RM95050.xml"},{"c":"95045","n":"Forestville","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":2287458,"u":"https://mamh.gouv.qc.ca/role/RM95045.xml"},{"c":"95018","n":"Les Bergeronnes","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":1030061,"u":"https://mamh.gouv.qc.ca/role/RM95018.xml"},{"c":"95025","n":"Les Escoumins","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":1963969,"u":"https://mamh.gouv.qc.ca/role/RM95025.xml"},{"c":"95032","n":"Longue-Rive","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":1298578,"u":"https://mamh.gouv.qc.ca/role/RM95032.xml"},{"c":"95040","n":"Portneuf-sur-Mer","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":590078,"u":"https://mamh.gouv.qc.ca/role/RM95040.xml"},{"c":"95010","n":"Sacré-Coeur","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":1815196,"u":"https://mamh.gouv.qc.ca/role/RM95010.xml"},{"c":"95005","n":"Tadoussac","r":"Côte-Nord","m":"MRC La Haute-Côte-Nord","s":1095912,"u":"https://mamh.gouv.qc.ca/role/RM95005.xml"},{"c":"98005","n":"Blanc-Sablon","r":"Côte-Nord","m":"MRC Le Golfe-du-Saint-Laurent","s":1227411,"u":"https://mamh.gouv.qc.ca/role/RM98005.xml"},{"c":"98010","n":"Bonne-Espérance","r":"Côte-Nord","m":"MRC Le Golfe-du-Saint-Laurent","s":732611,"u":"https://mamh.gouv.qc.ca/role/RM98010.xml"},{"c":"98015","n":"Côte-Nord-du-Golfe-du-Saint-Laurent","r":"Côte-Nord","m":"MRC Le Golfe-du-Saint-Laurent","s":1412191,"u":"https://mamh.gouv.qc.ca/role/RM98015.xml"},{"c":"98014","n":"Gros-Mécatina","r":"Côte-Nord","m":"MRC Le Golfe-du-Saint-Laurent","s":664909,"u":"https://mamh.gouv.qc.ca/role/RM98014.xml"},{"c":"98012","n":"Saint-Augustin","r":"Côte-Nord","m":"MRC Le Golfe-du-Saint-Laurent","s":641291,"u":"https://mamh.gouv.qc.ca/role/RM98012.xml"},{"c":"96020","n":"Baie-Comeau","r":"Côte-Nord","m":"MRC Manicouagan","s":11855003,"u":"https://mamh.gouv.qc.ca/role/RM96020.xml"},{"c":"96005","n":"Baie-Trinité","r":"Côte-Nord","m":"MRC Manicouagan","s":990566,"u":"https://donneesouvertes.affmunqc.net/role/RL96005_2026.xml"},{"c":"96035","n":"Chute-aux-Outardes","r":"Côte-Nord","m":"MRC Manicouagan","s":946839,"u":"https://donneesouvertes.affmunqc.net/role/RL96035_2026.xml"},{"c":"96015","n":"Franquelin","r":"Côte-Nord","m":"MRC Manicouagan","s":607759,"u":"https://donneesouvertes.affmunqc.net/role/RL96015_2026.xml"},{"c":"96010","n":"Godbout","r":"Côte-Nord","m":"MRC Manicouagan","s":613426,"u":"https://donneesouvertes.affmunqc.net/role/RL96010_2026.xml"},{"c":"96030","n":"Pointe-aux-Outardes","r":"Côte-Nord","m":"MRC Manicouagan","s":1174914,"u":"https://donneesouvertes.affmunqc.net/role/RL96030_2026.xml"},{"c":"96025","n":"Pointe-Lebel","r":"Côte-Nord","m":"MRC Manicouagan","s":1493970,"u":"https://donneesouvertes.affmunqc.net/role/RL96025_2026.xml"},{"c":"96040","n":"Ragueneau","r":"Côte-Nord","m":"MRC Manicouagan","s":1299965,"u":"https://donneesouvertes.affmunqc.net/role/RL96040_2026.xml"},{"c":"98030","n":"Aguanish","r":"Côte-Nord","m":"MRC Minganie","s":375756,"u":"https://mamh.gouv.qc.ca/role/RM98030.xml"},{"c":"98035","n":"Baie-Johan-Beetz","r":"Côte-Nord","m":"MRC Minganie","s":217286,"u":"https://mamh.gouv.qc.ca/role/RM98035.xml"},{"c":"98040","n":"Havre-Saint-Pierre","r":"Côte-Nord","m":"MRC Minganie","s":2937201,"u":"https://mamh.gouv.qc.ca/role/RM98040.xml"},{"c":"98020","n":"L\'Île-d\'Anticosti","r":"Côte-Nord","m":"MRC Minganie","s":488226,"u":"https://mamh.gouv.qc.ca/role/RM98020.xml"},{"c":"98045","n":"Longue-Pointe-de-Mingan","r":"Côte-Nord","m":"MRC Minganie","s":561373,"u":"https://mamh.gouv.qc.ca/role/RM98045.xml"},{"c":"98025","n":"Natashquan","r":"Côte-Nord","m":"MRC Minganie","s":450863,"u":"https://mamh.gouv.qc.ca/role/RM98025.xml"},{"c":"98055","n":"Rivière-au-Tonnerre","r":"Côte-Nord","m":"MRC Minganie","s":837563,"u":"https://mamh.gouv.qc.ca/role/RM98055.xml"},{"c":"98050","n":"Rivière-Saint-Jean","r":"Côte-Nord","m":"MRC Minganie","s":409596,"u":"https://mamh.gouv.qc.ca/role/RM98050.xml"},{"c":"97022","n":"Port-Cartier","r":"Côte-Nord","m":"MRC Sept-Rivières","s":4886190,"u":"https://mamh.gouv.qc.ca/role/RM97022.xml"},{"c":"97007","n":"Sept-Îles","r":"Côte-Nord","m":"MRC Sept-Rivières","s":15961155,"u":"https://donneesouvertes.affmunqc.net/role/RL97007_2026.xml"},{"c":"43027","n":"Sherbrooke","r":"Estrie","m":"","s":62157849,"u":"https://mamh.gouv.qc.ca/role/RM43027.xml"},{"c":"46005","n":"Abercorn","r":"Estrie","m":"MRC Brome-Missisquoi","s":491324,"u":"https://mamh.gouv.qc.ca/role/RM46005.xml"},{"c":"46035","n":"Bedford","r":"Estrie","m":"MRC Brome-Missisquoi","s":1636742,"u":"https://mamh.gouv.qc.ca/role/RM46035.xml"},{"c":"46040","n":"Bedford","r":"Estrie","m":"MRC Brome-Missisquoi","s":769274,"u":"https://mamh.gouv.qc.ca/role/RM46040.xml"},{"c":"46065","n":"Bolton-Ouest","r":"Estrie","m":"MRC Brome-Missisquoi","s":1340278,"u":"https://mamh.gouv.qc.ca/role/RM46065.xml"},{"c":"46090","n":"Brigham","r":"Estrie","m":"MRC Brome-Missisquoi","s":2248605,"u":"https://mamh.gouv.qc.ca/role/RM46090.xml"},{"c":"46070","n":"Brome","r":"Estrie","m":"MRC Brome-Missisquoi","s":358647,"u":"https://mamh.gouv.qc.ca/role/RM46070.xml"},{"c":"46078","n":"Bromont","r":"Estrie","m":"MRC Brome-Missisquoi","s":11447536,"u":"https://mamh.gouv.qc.ca/role/RM46078.xml"},{"c":"46080","n":"Cowansville","r":"Estrie","m":"MRC Brome-Missisquoi","s":8290240,"u":"https://mamh.gouv.qc.ca/role/RM46080.xml"},{"c":"46050","n":"Dunham","r":"Estrie","m":"MRC Brome-Missisquoi","s":3613456,"u":"https://mamh.gouv.qc.ca/role/RM46050.xml"},{"c":"46085","n":"East Farnham","r":"Estrie","m":"MRC Brome-Missisquoi","s":482326,"u":"https://mamh.gouv.qc.ca/role/RM46085.xml"},{"c":"46112","n":"Farnham","r":"Estrie","m":"MRC Brome-Missisquoi","s":6301227,"u":"https://donneesouvertes.affmunqc.net/role/RL46112_2026.xml"},{"c":"46010","n":"Frelighsburg","r":"Estrie","m":"MRC Brome-Missisquoi","s":1633658,"u":"https://mamh.gouv.qc.ca/role/RM46010.xml"},{"c":"46075","n":"Lac-Brome","r":"Estrie","m":"MRC Brome-Missisquoi","s":6673722,"u":"https://mamh.gouv.qc.ca/role/RM46075.xml"},{"c":"46100","n":"Notre-Dame-de-Stanbridge","r":"Estrie","m":"MRC Brome-Missisquoi","s":737437,"u":"https://mamh.gouv.qc.ca/role/RM46100.xml"},{"c":"46025","n":"Pike River","r":"Estrie","m":"MRC Brome-Missisquoi","s":667064,"u":"https://mamh.gouv.qc.ca/'
    'role/RM46025.xml"},{"c":"46017","n":"Saint-Armand","r":"Estrie","m":"MRC Brome-Missisquoi","s":1573134,"u":"https://mamh.gouv.qc.ca/role/RM46017.xml"},{"c":"46095","n":"Saint-Ignace-de-Stanbridge","r":"Estrie","m":"MRC Brome-Missisquoi","s":779394,"u":"https://mamh.gouv.qc.ca/role/RM46095.xml"},{"c":"46105","n":"Sainte-Sabine","r":"Estrie","m":"MRC Brome-Missisquoi","s":1017462,"u":"https://mamh.gouv.qc.ca/role/RM46105.xml"},{"c":"46045","n":"Stanbridge East","r":"Estrie","m":"MRC Brome-Missisquoi","s":866877,"u":"https://mamh.gouv.qc.ca/role/RM46045.xml"},{"c":"46030","n":"Stanbridge Station","r":"Estrie","m":"MRC Brome-Missisquoi","s":320453,"u":"https://mamh.gouv.qc.ca/role/RM46030.xml"},{"c":"46058","n":"Sutton","r":"Estrie","m":"MRC Brome-Missisquoi","s":6603778,"u":"https://mamh.gouv.qc.ca/role/RM46058.xml"},{"c":"44045","n":"Barnston-Ouest","r":"Estrie","m":"MRC Coaticook","s":850845,"u":"https://mamh.gouv.qc.ca/role/RM44045.xml"},{"c":"44037","n":"Coaticook","r":"Estrie","m":"MRC Coaticook","s":5850494,"u":"https://mamh.gouv.qc.ca/role/RM44037.xml"},{"c":"44071","n":"Compton","r":"Estrie","m":"MRC Coaticook","s":2815425,"u":"https://mamh.gouv.qc.ca/role/RM44071.xml"},{"c":"44023","n":"Dixville","r":"Estrie","m":"MRC Coaticook","s":889922,"u":"https://mamh.gouv.qc.ca/role/RM44023.xml"},{"c":"44010","n":"East Hereford","r":"Estrie","m":"MRC Coaticook","s":404781,"u":"https://mamh.gouv.qc.ca/role/RM44010.xml"},{"c":"44060","n":"Martinville","r":"Estrie","m":"MRC Coaticook","s":497430,"u":"https://mamh.gouv.qc.ca/role/RM44060.xml"},{"c":"44015","n":"Saint-Herménégilde","r":"Estrie","m":"MRC Coaticook","s":1490416,"u":"https://mamh.gouv.qc.ca/role/RM44015.xml"},{"c":"44003","n":"Saint-Malo","r":"Estrie","m":"MRC Coaticook","s":859787,"u":"https://mamh.gouv.qc.ca/role/RM44003.xml"},{"c":"44005","n":"Saint-Venant-de-Paquette","r":"Estrie","m":"MRC Coaticook","s":368228,"u":"https://mamh.gouv.qc.ca/role/RM44005.xml"},{"c":"44055","n":"Sainte-Edwidge-de-Clifton","r":"Estrie","m":"MRC Coaticook","s":734377,"u":"https://mamh.gouv.qc.ca/role/RM44055.xml"},{"c":"44050","n":"Stanstead-Est","r":"Estrie","m":"MRC Coaticook","s":1049963,"u":"https://mamh.gouv.qc.ca/role/RM44050.xml"},{"c":"44080","n":"Waterville","r":"Estrie","m":"MRC Coaticook","s":1547875,"u":"https://mamh.gouv.qc.ca/role/RM44080.xml"},{"c":"47017","n":"Granby","r":"Estrie","m":"MRC La Haute-Yamaska","s":33012903,"u":"https://mamh.gouv.qc.ca/role/RM47017.xml"},{"c":"47047","n":"Roxton Pond","r":"Estrie","m":"MRC La Haute-Yamaska","s":3224310,"u":"https://mamh.gouv.qc.ca/role/RM47047.xml"},{"c":"47010","n":"Saint-Alphonse-de-Granby","r":"Estrie","m":"MRC La Haute-Yamaska","s":2256635,"u":"https://mamh.gouv.qc.ca/role/RM47010.xml"},{"c":"47040","n":"Saint-Joachim-de-Shefford","r":"Estrie","m":"MRC La Haute-Yamaska","s":1426442,"u":"https://mamh.gouv.qc.ca/role/RM47040.xml"},{"c":"47055","n":"Sainte-Cécile-de-Milton","r":"Estrie","m":"MRC La Haute-Yamaska","s":1702483,"u":"https://mamh.gouv.qc.ca/role/RM47055.xml"},{"c":"47035","n":"Shefford","r":"Estrie","m":"MRC La Haute-Yamaska","s":4973924,"u":"https://mamh.gouv.qc.ca/role/RM47035.xml"},{"c":"47030","n":"Warden","r":"Estrie","m":"MRC La Haute-Yamaska","s":242268,"u":"https://mamh.gouv.qc.ca/role/RM47030.xml"},{"c":"47025","n":"Waterloo","r":"Estrie","m":"MRC La Haute-Yamaska","s":2858346,"u":"https://mamh.gouv.qc.ca/role/RM47025.xml"},{"c":"30055","n":"Audet","r":"Estrie","m":"MRC Le Granit","s":887717,"u":"https://mamh.gouv.qc.ca/role/RM30055.xml"},{"c":"30025","n":"Frontenac","r":"Estrie","m":"MRC Le Granit","s":1876733,"u":"https://mamh.gouv.qc.ca/role/RM30025.xml"},{"c":"30080","n":"Lac-Drolet","r":"Estrie","m":"MRC Le Granit","s":1471681,"u":"https://mamh.gouv.qc.ca/role/RM30080.xml"},{"c":"30030","n":"Lac-Mégantic","r":"Estrie","m":"MRC Le Granit","s":3589037,"u":"https://mamh.gouv.qc.ca/role/RM30030.xml"},{"c":"30095","n":"Lambton","r":"Estrie","m":"MRC Le Granit","s":2641656,"u":"https://mamh.gouv.qc.ca/role/RM30095.xml"},{"c":"30035","n":"Marston","r":"Estrie","m":"MRC Le Granit","s":996846,"u":"https://mamh.gouv.qc.ca/role/RM30035.xml"},{"c":"30040","n":"Milan","r":"Estrie","m":"MRC Le Granit","s":738455,"u":"https://mamh.gouv.qc.ca/role/RM30040.xml"},{"c":"30045","n":"Nantes","r":"Estrie","m":"MRC Le Granit","s":1686115,"u":"https://mamh.gouv.qc.ca/role/RM30045.xml"},{"c":"30010","n":"Notre-Dame-des-Bois","r":"Estrie","m":"MRC Le Granit","s":2671055,"u":"https://mamh.gouv.qc.ca/role/RM30010.xml"},{"c":"30020","n":"Piopolis","r":"Estrie","m":"MRC Le Granit","s":791681,"u":"https://mamh.gouv.qc.ca/role/RM30020.xml"},{"c":"30005","n":"Saint-Augustin-de-Woburn","r":"Estrie","m":"MRC Le Granit","s":1074059,"u":"https://mamh.gouv.qc.ca/role/RM30005.xml"},{"c":"30072","n":"Saint-Ludger","r":"Estrie","m":"MRC Le Granit","s":1466695,"u":"https://mamh.gouv.qc.ca/role/RM30072.xml"},{"c":"30070","n":"Saint-Robert-Bellarmin","r":"Estrie","m":"MRC Le Granit","s":855376,"u":"https://mamh.gouv.qc.ca/role/RM30070.xml"},{"c":"30100","n":"Saint-Romain","r":"Estrie","m":"MRC Le Granit","s":1416558,"u":"https://mamh.gouv.qc.ca/role/RM30100.xml"},{"c":"30085","n":"Saint-Sébastien","r":"Estrie","m":"MRC Le Granit","s":950525,"u":"https://mamh.gouv.qc.ca/role/RM30085.xml"},{"c":"30050","n":"Sainte-Cécile-de-Whitton","r":"Estrie","m":"MRC Le Granit","s":1371044,"u":"https://mamh.gouv.qc.ca/role/RM30050.xml"},{"c":"30105","n":"Stornoway","r":"Estrie","m":"MRC Le Granit","s":954832,"u":"https://mamh.gouv.qc.ca/role/RM30105.xml"},{"c":"30110","n":"Stratford","r":"Estrie","m":"MRC Le Granit","s":2379774,"u":"https://mamh.gouv.qc.ca/role/RM30110.xml"},{"c":"30015","n":"Val-Racine","r":"Estrie","m":"MRC Le Granit","s":549151,"u":"https://mamh.gouv.qc.ca/role/RM30015.xml"},{"c":"41055","n":"Ascot Corner","r":"Estrie","m":"MRC Le Haut-Saint-François","s":2351495,"u":"https://mamh.gouv.qc.ca/role/RM41055.xml"},{"c":"41070","n":"Bury","r":"Estrie","m":"MRC Le Haut-Saint-François","s":1638627,"u":"https://mamh.gouv.qc.ca/role/RM41070.xml"},{"c":"41020","n":"Chartierville","r":"Estrie","m":"MRC Le Haut-Saint-François","s":717299,"u":"https://mamh.gouv.qc.ca/role/RM41020.xml"},{"c":"41038","n":"Cookshire-Eaton","r":"Estrie","m":"MRC Le Haut-Saint-François","s":4604005,"u":"https://mamh.gouv.qc.ca/role/RM41038.xml"},{"c":"41117","n":"Dudswell","r":"Estrie","m":"MRC Le Haut-Saint-François","s":2408231,"u":"https://mamh.gouv.qc.ca/role/RM41117.xml"},{"c":"41060","n":"East Angus","r":"Estrie","m":"MRC Le Haut-Saint-François","s":2242969,"u":"https://mamh.gouv.qc.ca/role/RM41060.xml"},{"c":"41075","n":"Hampden","r":"Estrie","m":"MRC Le Haut-Saint-François","s":394282,"u":"https://mamh.gouv.qc.ca/role/RM41075.xml"},{"c":"41027","n":"La Patrie","r":"Estrie","m":"MRC Le Haut-Saint-François","s":1438795,"u":"https://mamh.gouv.qc.ca/role/RM41027.xml"},{"c":"41085","n":"Lingwick","r":"Estrie","m":"MRC Le Haut-Saint-François","s":767307,"u":"https://mamh.gouv.qc.ca/role/RM41085.xml"},{"c":"41037","n":"Newport","r":"Estrie","m":"MRC Le Haut-Saint-François","s":1305130,"u":"https://mamh.gouv.qc.ca/role/RM41037.xml"},{"c":"41012","n":"Saint-Isidore-de-Clifton","r":"Estrie","m":"MRC Le Haut-Saint-François","s":1064515,"u":"https://mamh.gouv.qc.ca/role/RM41012.xml"},{"c":"41080","n":"Scotstown","r":"Estrie","m":"MRC Le Haut-Saint-François","s":512188,"u":"https://mamh.gouv.qc.ca/role/RM41080.xml"},{"c":"41098","n":"Weedon","r":"Estrie","m":"MRC Le Haut-Saint-François","s":3443774,"u":"https://mamh.gouv.qc.ca/role/RM41098.xml"},{"c":"41065","n":"Westbury","r":"Estrie","m":"MRC Le Haut-Saint-François","s":989276,"u":"https://mamh.gouv.qc.ca/role/RM41065.xml"},{"c":"42040","n":"Bonsecours","r":"Estrie","m":"MRC Le Val-Saint-François","s":828153,"u":"https://mamh.gouv.qc.ca/role/RM42040.xml"},{"c":"42110","n":"Cleveland","r":"Estrie","m":"MRC Le Val-Saint-François","s":1576480,"u":"https://mamh.gouv.qc.ca/role/RM42110.xml"},{"c":"42070","n":"Kingsbury","r":"Estrie","m":"MRC Le Val-Sai'
    'nt-François","s":145888,"u":"https://mamh.gouv.qc.ca/role/RM42070.xml"},{"c":"42045","n":"Lawrenceville","r":"Estrie","m":"MRC Le Val-Saint-François","s":482028,"u":"https://mamh.gouv.qc.ca/role/RM42045.xml"},{"c":"42065","n":"Maricourt","r":"Estrie","m":"MRC Le Val-Saint-François","s":535142,"u":"https://mamh.gouv.qc.ca/role/RM42065.xml"},{"c":"42075","n":"Melbourne","r":"Estrie","m":"MRC Le Val-Saint-François","s":1360093,"u":"https://mamh.gouv.qc.ca/role/RM42075.xml"},{"c":"42032","n":"Racine","r":"Estrie","m":"MRC Le Val-Saint-François","s":1616544,"u":"https://mamh.gouv.qc.ca/role/RM42032.xml"},{"c":"42098","n":"Richmond","r":"Estrie","m":"MRC Le Val-Saint-François","s":1730276,"u":"https://mamh.gouv.qc.ca/role/RM42098.xml"},{"c":"42100","n":"Saint-Claude","r":"Estrie","m":"MRC Le Val-Saint-François","s":1345778,"u":"https://mamh.gouv.qc.ca/role/RM42100.xml"},{"c":"42025","n":"Saint-Denis-de-Brompton","r":"Estrie","m":"MRC Le Val-Saint-François","s":3726218,"u":"https://mamh.gouv.qc.ca/role/RM42025.xml"},{"c":"42020","n":"Saint-François-Xavier-de-Brompton","r":"Estrie","m":"MRC Le Val-Saint-François","s":1886061,"u":"https://mamh.gouv.qc.ca/role/RM42020.xml"},{"c":"42050","n":"Sainte-Anne-de-la-Rochelle","r":"Estrie","m":"MRC Le Val-Saint-François","s":673827,"u":"https://mamh.gouv.qc.ca/role/RM42050.xml"},{"c":"42005","n":"Stoke","r":"Estrie","m":"MRC Le Val-Saint-François","s":2383033,"u":"https://mamh.gouv.qc.ca/role/RM42005.xml"},{"c":"42078","n":"Ulverton","r":"Estrie","m":"MRC Le Val-Saint-François","s":568406,"u":"https://mamh.gouv.qc.ca/role/RM42078.xml"},{"c":"42095","n":"Val-Joli","r":"Estrie","m":"MRC Le Val-Saint-François","s":1378910,"u":"https://mamh.gouv.qc.ca/role/RM42095.xml"},{"c":"42055","n":"Valcourt","r":"Estrie","m":"MRC Le Val-Saint-François","s":1096557,"u":"https://mamh.gouv.qc.ca/role/RM42055.xml"},{"c":"42060","n":"Valcourt","r":"Estrie","m":"MRC Le Val-Saint-François","s":1074044,"u":"https://mamh.gouv.qc.ca/role/RM42060.xml"},{"c":"42088","n":"Windsor","r":"Estrie","m":"MRC Le Val-Saint-François","s":2735419,"u":"https://mamh.gouv.qc.ca/role/RM42088.xml"},{"c":"40047","n":"Danville","r":"Estrie","m":"MRC Les Sources","s":3373715,"u":"https://donneesouvertes.affmunqc.net/role/RL40047_2026.xml"},{"c":"40005","n":"Ham-Sud","r":"Estrie","m":"MRC Les Sources","s":685631,"u":"https://donneesouvertes.affmunqc.net/role/RL40005_2026.xml"},{"c":"40010","n":"Saint-Adrien","r":"Estrie","m":"MRC Les Sources","s":796351,"u":"https://donneesouvertes.affmunqc.net/role/RL40010_2026.xml"},{"c":"40025","n":"Saint-Camille","r":"Estrie","m":"MRC Les Sources","s":768883,"u":"https://donneesouvertes.affmunqc.net/role/RL40025_2026.xml"},{"c":"40032","n":"Saint-Georges-de-Windsor","r":"Estrie","m":"MRC Les Sources","s":1250397,"u":"https://donneesouvertes.affmunqc.net/role/RL40032_2026.xml"},{"c":"40043","n":"Val-des-Sources","r":"Estrie","m":"MRC Les Sources","s":4209118,"u":"https://donneesouvertes.affmunqc.net/role/RL40043_2026.xml"},{"c":"40017","n":"Wotton","r":"Estrie","m":"MRC Les Sources","s":1731853,"u":"https://donneesouvertes.affmunqc.net/role/RL40017_2026.xml"},{"c":"45085","n":"Austin","r":"Estrie","m":"MRC Memphrémagog","s":3348029,"u":"https://mamh.gouv.qc.ca/role/RM45085.xml"},{"c":"45035","n":"Ayer\'s Cliff","r":"Estrie","m":"MRC Memphrémagog","s":1195621,"u":"https://mamh.gouv.qc.ca/role/RM45035.xml"},{"c":"45095","n":"Bolton-Est","r":"Estrie","m":"MRC Memphrémagog","s":2225302,"u":"https://mamh.gouv.qc.ca/role/RM45095.xml"},{"c":"45093","n":"Eastman","r":"Estrie","m":"MRC Memphrémagog","s":4253617,"u":"https://mamh.gouv.qc.ca/role/RM45093.xml"},{"c":"45043","n":"Hatley","r":"Estrie","m":"MRC Memphrémagog","s":1214168,"u":"https://mamh.gouv.qc.ca/role/RM45043.xml"},{"c":"45055","n":"Hatley","r":"Estrie","m":"MRC Memphrémagog","s":2075090,"u":"https://mamh.gouv.qc.ca/role/RM45055.xml"},{"c":"45072","n":"Magog","r":"Estrie","m":"MRC Memphrémagog","s":19907601,"u":"https://mamh.gouv.qc.ca/role/RM45072.xml"},{"c":"45050","n":"North Hatley","r":"Estrie","m":"MRC Memphrémagog","s":766986,"u":"https://mamh.gouv.qc.ca/role/RM45050.xml"},{"c":"45020","n":"Ogden","r":"Estrie","m":"MRC Memphrémagog","s":1160666,"u":"https://mamh.gouv.qc.ca/role/RM45020.xml"},{"c":"45115","n":"Orford","r":"Estrie","m":"MRC Memphrémagog","s":6152107,"u":"https://mamh.gouv.qc.ca/role/RM45115.xml"},{"c":"45030","n":"Potton","r":"Estrie","m":"MRC Memphrémagog","s":4736283,"u":"https://mamh.gouv.qc.ca/role/RM45030.xml"},{"c":"45080","n":"Saint-Benoît-du-Lac","r":"Estrie","m":"MRC Memphrémagog","s":2431,"u":"https://donneesouvertes.affmunqc.net/role/RL45080_2026.xml"},{"c":"45100","n":"Saint-Étienne-de-Bolton","r":"Estrie","m":"MRC Memphrémagog","s":1225801,"u":"https://mamh.gouv.qc.ca/role/RM45100.xml"},{"c":"45060","n":"Sainte-Catherine-de-Hatley","r":"Estrie","m":"MRC Memphrémagog","s":2769087,"u":"https://mamh.gouv.qc.ca/role/RM45060.xml"},{"c":"45008","n":"Stanstead","r":"Estrie","m":"MRC Memphrémagog","s":1934236,"u":"https://mamh.gouv.qc.ca/role/RM45008.xml"},{"c":"45025","n":"Stanstead","r":"Estrie","m":"MRC Memphrémagog","s":2181909,"u":"https://mamh.gouv.qc.ca/role/RM45025.xml"},{"c":"45105","n":"Stukely-Sud","r":"Estrie","m":"MRC Memphrémagog","s":1344023,"u":"https://mamh.gouv.qc.ca/role/RM45105.xml"},{"c":"01042","n":"Grosse-Île","r":"Gaspésie--Îles-de-la-Madeleine","m":"","s":587005,"u":"https://mamh.gouv.qc.ca/role/RM01042.xml"},{"c":"01023","n":"Les Îles-de-la-Madeleine","r":"Gaspésie--Îles-de-la-Madeleine","m":"","s":11709386,"u":"https://mamh.gouv.qc.ca/role/RM01023.xml"},{"c":"06013","n":"Carleton-sur-Mer","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":4530214,"u":"https://mamh.gouv.qc.ca/role/RM06013.xml"},{"c":"06025","n":"Escuminac","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":976096,"u":"https://mamh.gouv.qc.ca/role/RM06025.xml"},{"c":"06060","n":"L\'Ascension-de-Patapédia","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":430607,"u":"https://mamh.gouv.qc.ca/role/RM06060.xml"},{"c":"06005","n":"Maria","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":2459938,"u":"https://mamh.gouv.qc.ca/role/RM06005.xml"},{"c":"06045","n":"Matapédia","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":761500,"u":"https://mamh.gouv.qc.ca/role/RM06045.xml"},{"c":"06020","n":"Nouvelle","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":2327084,"u":"https://mamh.gouv.qc.ca/role/RM06020.xml"},{"c":"06030","n":"Pointe-à-la-Croix","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":1473743,"u":"https://mamh.gouv.qc.ca/role/RM06030.xml"},{"c":"06035","n":"Ristigouche-Sud-Est","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":326002,"u":"https://mamh.gouv.qc.ca/role/RM06035.xml"},{"c":"06050","n":"Saint-Alexis-de-Matapédia","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":825610,"u":"https://mamh.gouv.qc.ca/role/RM06050.xml"},{"c":"06040","n":"Saint-André-de-Restigouche","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":477046,"u":"https://mamh.gouv.qc.ca/role/RM06040.xml"},{"c":"06055","n":"Saint-François-d\'Assise","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Avignon","s":924691,"u":"https://mamh.gouv.qc.ca/role/RM06055.xml"},{"c":"05045","n":"Bonaventure","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":3566280,"u":"https://mamh.gouv.qc.ca/role/RM05045.xml"},{"c":"05060","n":"Caplan","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":2057403,"u":"https://mamh.gouv.qc.ca/role/RM05060.xml"},{"c":"05077","n":"Cascapédia--Saint-Jules","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":1229689,"u":"https://mamh.gouv.qc.ca/role/RM05077.xml"},{"c":"05025","n":"Hope","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":869650,"u":"https://mamh.gouv.qc.ca/role/RM05025.xml"},{"c":"05020","n":"Hope Town","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":670672,"u":"https://mamh.gouv.qc.ca/role/RM05020.xml"},{"c":"050'
    '40","n":"New Carlisle","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":1760097,"u":"https://mamh.gouv.qc.ca/role/RM05040.xml"},{"c":"05070","n":"New Richmond","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":3856246,"u":"https://mamh.gouv.qc.ca/role/RM05070.xml"},{"c":"05032","n":"Paspébiac","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":3175136,"u":"https://mamh.gouv.qc.ca/role/RM05032.xml"},{"c":"05065","n":"Saint-Alphonse","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":1029789,"u":"https://mamh.gouv.qc.ca/role/RM05065.xml"},{"c":"05050","n":"Saint-Elzéar","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":1004000,"u":"https://mamh.gouv.qc.ca/role/RM05050.xml"},{"c":"05015","n":"Saint-Godefroi","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":552782,"u":"https://mamh.gouv.qc.ca/role/RM05015.xml"},{"c":"05055","n":"Saint-Siméon","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":1430725,"u":"https://mamh.gouv.qc.ca/role/RM05055.xml"},{"c":"05010","n":"Shigawake","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Bonaventure","s":604694,"u":"https://mamh.gouv.qc.ca/role/RM05010.xml"},{"c":"03010","n":"Cloridorme","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Côte-de-Gaspé","s":1163701,"u":"https://mamh.gouv.qc.ca/role/RM03010.xml"},{"c":"03005","n":"Gaspé","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Côte-de-Gaspé","s":14927375,"u":"https://mamh.gouv.qc.ca/role/RM03005.xml"},{"c":"03020","n":"Grande-Vallée","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Côte-de-Gaspé","s":1180549,"u":"https://mamh.gouv.qc.ca/role/RM03020.xml"},{"c":"03025","n":"Murdochville","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Côte-de-Gaspé","s":823107,"u":"https://mamh.gouv.qc.ca/role/RM03025.xml"},{"c":"03015","n":"Petite-Vallée","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Côte-de-Gaspé","s":395446,"u":"https://mamh.gouv.qc.ca/role/RM03015.xml"},{"c":"04047","n":"Cap-Chat","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":2905834,"u":"https://mamh.gouv.qc.ca/role/RM04047.xml"},{"c":"04030","n":"La Martre","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":562260,"u":"https://mamh.gouv.qc.ca/role/RM04030.xml"},{"c":"04025","n":"Marsoui","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":446943,"u":"https://mamh.gouv.qc.ca/role/RM04025.xml"},{"c":"04015","n":"Mont-Saint-Pierre","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":386865,"u":"https://mamh.gouv.qc.ca/role/RM04015.xml"},{"c":"04020","n":"Rivière-à-Claude","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":370334,"u":"https://mamh.gouv.qc.ca/role/RM04020.xml"},{"c":"04010","n":"Saint-Maxime-du-Mont-Louis","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":1489356,"u":"https://mamh.gouv.qc.ca/role/RM04010.xml"},{"c":"04037","n":"Sainte-Anne-des-Monts","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":5488609,"u":"https://mamh.gouv.qc.ca/role/RM04037.xml"},{"c":"04005","n":"Sainte-Madeleine-de-la-Rivière-Madeleine","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC La Haute-Gaspésie","s":1000052,"u":"https://mamh.gouv.qc.ca/role/RM04005.xml"},{"c":"02028","n":"Chandler","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Le Rocher-Percé","s":5131070,"u":"https://mamh.gouv.qc.ca/role/RM02028.xml"},{"c":"02015","n":"Grande-Rivière","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Le Rocher-Percé","s":2186095,"u":"https://mamh.gouv.qc.ca/role/RM02015.xml"},{"c":"02005","n":"Percé","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Le Rocher-Percé","s":3873145,"u":"https://mamh.gouv.qc.ca/role/RM02005.xml"},{"c":"02047","n":"Port-Daniel--Gascons","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Le Rocher-Percé","s":2390891,"u":"https://mamh.gouv.qc.ca/role/RM02047.xml"},{"c":"02010","n":"Sainte-Thérèse-de-Gaspé","r":"Gaspésie--Îles-de-la-Madeleine","m":"MRC Le Rocher-Percé","s":784636,"u":"https://mamh.gouv.qc.ca/role/RM02010.xml"},{"c":"52035","n":"Berthierville","r":"Lanaudière","m":"MRC D\'Autray","s":2145126,"u":"https://mamh.gouv.qc.ca/role/RM52035.xml"},{"c":"52050","n":"La Visitation-de-l\'Île-Dupas","r":"Lanaudière","m":"MRC D\'Autray","s":839721,"u":"https://mamh.gouv.qc.ca/role/RM52050.xml"},{"c":"52017","n":"Lanoraie","r":"Lanaudière","m":"MRC D\'Autray","s":4333660,"u":"https://mamh.gouv.qc.ca/role/RM52017.xml"},{"c":"52007","n":"Lavaltrie","r":"Lanaudière","m":"MRC D\'Autray","s":8812380,"u":"https://mamh.gouv.qc.ca/role/RM52007.xml"},{"c":"52095","n":"Mandeville","r":"Lanaudière","m":"MRC D\'Autray","s":4759832,"u":"https://mamh.gouv.qc.ca/role/RM52095.xml"},{"c":"52055","n":"Saint-Barthélemy","r":"Lanaudière","m":"MRC D\'Autray","s":3076368,"u":"https://mamh.gouv.qc.ca/role/RM52055.xml"},{"c":"52075","n":"Saint-Cléophas-de-Brandon","r":"Lanaudière","m":"MRC D\'Autray","s":326113,"u":"https://mamh.gouv.qc.ca/role/RM52075.xml"},{"c":"52062","n":"Saint-Cuthbert","r":"Lanaudière","m":"MRC D\'Autray","s":2584342,"u":"https://mamh.gouv.qc.ca/role/RM52062.xml"},{"c":"52090","n":"Saint-Didace","r":"Lanaudière","m":"MRC D\'Autray","s":1805286,"u":"https://mamh.gouv.qc.ca/role/RM52090.xml"},{"c":"52080","n":"Saint-Gabriel","r":"Lanaudière","m":"MRC D\'Autray","s":2018162,"u":"https://mamh.gouv.qc.ca/role/RM52080.xml"},{"c":"52085","n":"Saint-Gabriel-de-Brandon","r":"Lanaudière","m":"MRC D\'Autray","s":3894318,"u":"https://mamh.gouv.qc.ca/role/RM52085.xml"},{"c":"52045","n":"Saint-Ignace-de-Loyola","r":"Lanaudière","m":"MRC D\'Autray","s":2155721,"u":"https://mamh.gouv.qc.ca/role/RM52045.xml"},{"c":"52070","n":"Saint-Norbert","r":"Lanaudière","m":"MRC D\'Autray","s":1212461,"u":"https://mamh.gouv.qc.ca/role/RM52070.xml"},{"c":"52030","n":"Sainte-Élisabeth","r":"Lanaudière","m":"MRC D\'Autray","s":1505581,"u":"https://mamh.gouv.qc.ca/role/RM52030.xml"},{"c":"52040","n":"Sainte-Geneviève-de-Berthier","r":"Lanaudière","m":"MRC D\'Autray","s":2148605,"u":"https://mamh.gouv.qc.ca/role/RM52040.xml"},{"c":"61013","n":"Crabtree","r":"Lanaudière","m":"MRC Joliette","s":2239897,"u":"https://mamh.gouv.qc.ca/role/RM61013.xml"},{"c":"61025","n":"Joliette","r":"Lanaudière","m":"MRC Joliette","s":8877118,"u":"https://donneesouvertes.affmunqc.net/role/RL61025_2026.xml"},{"c":"61045","n":"Notre-Dame-de-Lourdes","r":"Lanaudière","m":"MRC Joliette","s":2293885,"u":"https://mamh.gouv.qc.ca/role/RM61045.xml"},{"c":"61030","n":"Notre-Dame-des-Prairies","r":"Lanaudière","m":"MRC Joliette","s":5507712,"u":"https://mamh.gouv.qc.ca/role/RM61030.xml"},{"c":"61040","n":"Saint-Ambroise-de-Kildare","r":"Lanaudière","m":"MRC Joliette","s":3309795,"u":"https://mamh.gouv.qc.ca/role/RM61040.xml"},{"c":"61035","n":"Saint-Charles-Borromée","r":"Lanaudière","m":"MRC Joliette","s":6383469,"u":"https://mamh.gouv.qc.ca/role/RM61035.xml"},{"c":"61005","n":"Saint-Paul","r":"Lanaudière","m":"MRC Joliette","s":4281508,"u":"https://mamh.gouv.qc.ca/role/RM61005.xml"},{"c":"61020","n":"Saint-Pierre","r":"Lanaudière","m":"MRC Joliette","s":293202,"u":"https://mamh.gouv.qc.ca/role/RM61020.xml"},{"c":"61027","n":"Saint-Thomas","r":"Lanaudière","m":"MRC Joliette","s":2760271,"u":"https://mamh.gouv.qc.ca/role/RM61027.xml"},{"c":"61050","n":"Sainte-Mélanie","r":"Lanaudière","m":"MRC Joliette","s":3005075,"u":"https://mamh.gouv.qc.ca/role/RM61050.xml"},{"c":"60005","n":"Charlemagne","r":"Lanaudière","m":"MRC L\'Assomption","s":3032975,"u":"https://mamh.gouv.qc.ca/role/RM60005.xml"},{"c":"60028","n":"L\'Assomption","r":"Lanaudière","m":"MRC L\'Assomption","s":13122623,"u":"https://mamh.gouv.qc.ca/role/RM60028.xml"},{"c":"60037","n":"L\'Épiphanie","r":"Lanaudière","m":"MRC L\'Assomption","s":5315889,"u":"https://mamh.gouv.qc.ca/role/RM60037.xml"},{"c":"60013","n":"Repentigny","r":"Lanaudière","m":"MRC L\'Assomption","s":45527796,"u":"https://donneesouvertes.affmunqc.net/role/RL60013_2026.xml"},{"c":"60020","n":"Saint-Sulpice","r":"Lanaudière","m":"MRC L\'Assomption","s":2524758'
    ',"u":"https://mamh.gouv.qc.ca/role/RM60020.xml"},{"c":"64015","n":"Mascouche","r":"Lanaudière","m":"MRC Les Moulins","s":28947957,"u":"https://mamh.gouv.qc.ca/role/RM64015.xml"},{"c":"64008","n":"Terrebonne","r":"Lanaudière","m":"MRC Les Moulins","s":60019325,"u":"https://mamh.gouv.qc.ca/role/RM64008.xml"},{"c":"62047","n":"Chertsey","r":"Lanaudière","m":"MRC Matawinie","s":13520771,"u":"https://mamh.gouv.qc.ca/role/RM62047.xml"},{"c":"62053","n":"Entrelacs","r":"Lanaudière","m":"MRC Matawinie","s":2779455,"u":"https://mamh.gouv.qc.ca/role/RM62053.xml"},{"c":"62055","n":"Notre-Dame-de-la-Merci","r":"Lanaudière","m":"MRC Matawinie","s":2937842,"u":"https://mamh.gouv.qc.ca/role/RM62055.xml"},{"c":"62037","n":"Rawdon","r":"Lanaudière","m":"MRC Matawinie","s":12607339,"u":"https://mamh.gouv.qc.ca/role/RM62037.xml"},{"c":"62025","n":"Saint-Alphonse-Rodriguez","r":"Lanaudière","m":"MRC Matawinie","s":5568570,"u":"https://mamh.gouv.qc.ca/role/RM62025.xml"},{"c":"62065","n":"Saint-Côme","r":"Lanaudière","m":"MRC Matawinie","s":7520993,"u":"https://mamh.gouv.qc.ca/role/RM62065.xml"},{"c":"62075","n":"Saint-Damien","r":"Lanaudière","m":"MRC Matawinie","s":4353042,"u":"https://mamh.gouv.qc.ca/role/RM62075.xml"},{"c":"62060","n":"Saint-Donat","r":"Lanaudière","m":"MRC Matawinie","s":10886268,"u":"https://mamh.gouv.qc.ca/role/RM62060.xml"},{"c":"62007","n":"Saint-Félix-de-Valois","r":"Lanaudière","m":"MRC Matawinie","s":5568000,"u":"https://mamh.gouv.qc.ca/role/RM62007.xml"},{"c":"62015","n":"Saint-Jean-de-Matha","r":"Lanaudière","m":"MRC Matawinie","s":5838429,"u":"https://mamh.gouv.qc.ca/role/RM62015.xml"},{"c":"62085","n":"Saint-Michel-des-Saints","r":"Lanaudière","m":"MRC Matawinie","s":6559867,"u":"https://mamh.gouv.qc.ca/role/RM62085.xml"},{"c":"62080","n":"Saint-Zénon","r":"Lanaudière","m":"MRC Matawinie","s":3898134,"u":"https://mamh.gouv.qc.ca/role/RM62080.xml"},{"c":"62020","n":"Sainte-Béatrix","r":"Lanaudière","m":"MRC Matawinie","s":3357560,"u":"https://mamh.gouv.qc.ca/role/RM62020.xml"},{"c":"62070","n":"Sainte-Émélie-de-l\'Énergie","r":"Lanaudière","m":"MRC Matawinie","s":2839717,"u":"https://mamh.gouv.qc.ca/role/RM62070.xml"},{"c":"62030","n":"Sainte-Marcelline-de-Kildare","r":"Lanaudière","m":"MRC Matawinie","s":2488104,"u":"https://mamh.gouv.qc.ca/role/RM62030.xml"},{"c":"63023","n":"Saint-Alexis","r":"Lanaudière","m":"MRC Montcalm","s":1583988,"u":"https://mamh.gouv.qc.ca/role/RM63023.xml"},{"c":"63055","n":"Saint-Calixte","r":"Lanaudière","m":"MRC Montcalm","s":8381675,"u":"https://mamh.gouv.qc.ca/role/RM63055.xml"},{"c":"63030","n":"Saint-Esprit","r":"Lanaudière","m":"MRC Montcalm","s":2124301,"u":"https://mamh.gouv.qc.ca/role/RM63030.xml"},{"c":"63013","n":"Saint-Jacques","r":"Lanaudière","m":"MRC Montcalm","s":3557672,"u":"https://mamh.gouv.qc.ca/role/RM63013.xml"},{"c":"63065","n":"Saint-Liguori","r":"Lanaudière","m":"MRC Montcalm","s":2095420,"u":"https://mamh.gouv.qc.ca/role/RM63065.xml"},{"c":"63048","n":"Saint-Lin--Laurentides","r":"Lanaudière","m":"MRC Montcalm","s":14606753,"u":"https://mamh.gouv.qc.ca/role/RM63048.xml"},{"c":"63035","n":"Saint-Roch-de-l\'Achigan","r":"Lanaudière","m":"MRC Montcalm","s":3975682,"u":"https://mamh.gouv.qc.ca/role/RM63035.xml"},{"c":"63040","n":"Saint-Roch-Ouest","r":"Lanaudière","m":"MRC Montcalm","s":388085,"u":"https://mamh.gouv.qc.ca/role/RM63040.xml"},{"c":"63060","n":"Sainte-Julienne","r":"Lanaudière","m":"MRC Montcalm","s":10269982,"u":"https://mamh.gouv.qc.ca/role/RM63060.xml"},{"c":"63005","n":"Sainte-Marie-Salomé","r":"Lanaudière","m":"MRC Montcalm","s":1216416,"u":"https://mamh.gouv.qc.ca/role/RM63005.xml"},{"c":"74005","n":"Mirabel","r":"Laurentides","m":"","s":37481864,"u":"https://mamh.gouv.qc.ca/role/RM74005.xml"},{"c":"79065","n":"Chute-Saint-Philippe","r":"Laurentides","m":"MRC Antoine-Labelle","s":1623908,"u":"https://donneesouvertes.affmunqc.net/role/RL79065_2026.xml"},{"c":"79097","n":"Ferme-Neuve","r":"Laurentides","m":"MRC Antoine-Labelle","s":2936119,"u":"https://donneesouvertes.affmunqc.net/role/RL79097_2026.xml"},{"c":"79025","n":"Kiamika","r":"Laurentides","m":"MRC Antoine-Labelle","s":1189971,"u":"https://donneesouvertes.affmunqc.net/role/RL79025_2026.xml"},{"c":"79050","n":"L\'Ascension","r":"Laurentides","m":"MRC Antoine-Labelle","s":1796259,"u":"https://donneesouvertes.affmunqc.net/role/RL79050_2026.xml"},{"c":"79047","n":"La Macaza","r":"Laurentides","m":"MRC Antoine-Labelle","s":1773342,"u":"https://donneesouvertes.affmunqc.net/role/RL79047_2026.xml"},{"c":"79078","n":"Lac-des-Écorces","r":"Laurentides","m":"MRC Antoine-Labelle","s":2973787,"u":"https://donneesouvertes.affmunqc.net/role/RL79078_2026.xml"},{"c":"79015","n":"Lac-du-Cerf","r":"Laurentides","m":"MRC Antoine-Labelle","s":1052059,"u":"https://donneesouvertes.affmunqc.net/role/RL79015_2026.xml"},{"c":"79060","n":"Lac-Saguay","r":"Laurentides","m":"MRC Antoine-Labelle","s":1186147,"u":"https://donneesouvertes.affmunqc.net/role/RL79060_2026.xml"},{"c":"79105","n":"Lac-Saint-Paul","r":"Laurentides","m":"MRC Antoine-Labelle","s":1124894,"u":"https://donneesouvertes.affmunqc.net/role/RL79105_2026.xml"},{"c":"79088","n":"Mont-Laurier","r":"Laurentides","m":"MRC Antoine-Labelle","s":9348225,"u":"https://donneesouvertes.affmunqc.net/role/RL79088_2026.xml"},{"c":"79110","n":"Mont-Saint-Michel","r":"Laurentides","m":"MRC Antoine-Labelle","s":877274,"u":"https://donneesouvertes.affmunqc.net/role/RL79110_2026.xml"},{"c":"79030","n":"Nominingue","r":"Laurentides","m":"MRC Antoine-Labelle","s":4558793,"u":"https://donneesouvertes.affmunqc.net/role/RL79030_2026.xml"},{"c":"79010","n":"Notre-Dame-de-Pontmain","r":"Laurentides","m":"MRC Antoine-Labelle","s":2131255,"u":"https://donneesouvertes.affmunqc.net/role/RL79010_2026.xml"},{"c":"79005","n":"Notre-Dame-du-Laus","r":"Laurentides","m":"MRC Antoine-Labelle","s":4095333,"u":"https://donneesouvertes.affmunqc.net/role/RL79005_2026.xml"},{"c":"79037","n":"Rivière-Rouge","r":"Laurentides","m":"MRC Antoine-Labelle","s":5167561,"u":"https://donneesouvertes.affmunqc.net/role/RL79037_2026.xml"},{"c":"79022","n":"Saint-Aimé-du-Lac-des-Îles","r":"Laurentides","m":"MRC Antoine-Labelle","s":1230109,"u":"https://donneesouvertes.affmunqc.net/role/RL79022_2026.xml"},{"c":"79115","n":"Sainte-Anne-du-Lac","r":"Laurentides","m":"MRC Antoine-Labelle","s":1080231,"u":"https://donneesouvertes.affmunqc.net/role/RL79115_2026.xml"},{"c":"76043","n":"Brownsburg-Chatham","r":"Laurentides","m":"MRC Argenteuil","s":9996312,"u":"https://mamh.gouv.qc.ca/role/RM76043.xml"},{"c":"76025","n":"Gore","r":"Laurentides","m":"MRC Argenteuil","s":5644397,"u":"https://mamh.gouv.qc.ca/role/RM76025.xml"},{"c":"76055","n":"Grenville","r":"Laurentides","m":"MRC Argenteuil","s":1205119,"u":"https://mamh.gouv.qc.ca/role/RM76055.xml"},{"c":"76052","n":"Grenville-sur-la-Rouge","r":"Laurentides","m":"MRC Argenteuil","s":6029655,"u":"https://mamh.gouv.qc.ca/role/RM76052.xml"},{"c":"76065","n":"Harrington","r":"Laurentides","m":"MRC Argenteuil","s":4188763,"u":"https://mamh.gouv.qc.ca/role/RM76065.xml"},{"c":"76020","n":"Lachute","r":"Laurentides","m":"MRC Argenteuil","s":9119562,"u":"https://mamh.gouv.qc.ca/role/RM76020.xml"},{"c":"76030","n":"Mille-Isles","r":"Laurentides","m":"MRC Argenteuil","s":2812923,"u":"https://mamh.gouv.qc.ca/role/RM76030.xml"},{"c":"76008","n":"Saint-André-d\'Argenteuil","r":"Laurentides","m":"MRC Argenteuil","s":4065180,"u":"https://mamh.gouv.qc.ca/role/RM76008.xml"},{"c":"76035","n":"Wentworth","r":"Laurentides","m":"MRC Argenteuil","s":3198099,"u":"https://mamh.gouv.qc.ca/role/RM76035.xml"},{"c":"72010","n":"Deux-Montagnes","r":"Laurentides","m":"MRC Deux-Montagnes","s":8618239,"u":"https://mamh.gouv.qc.ca/role/RM72010.xml"},{"c":"72032","n":"Oka","r":"Laurentides","m":"MRC Deux-Montagnes","s":3848216,"u":"https://mamh.gouv.qc.ca/role/RM72032.xml"},{"c":"72020","n":"Pointe-Calumet","r":"Laurentides","m":"MRC Deux-Montagnes","s":3736297,"u":"https://mamh.gouv.qc.ca/role/RM72020.xml"},{"c":"72005","n"'
    ':"Saint-Eustache","r":"Laurentides","m":"MRC Deux-Montagnes","s":23348327,"u":"https://donneesouvertes.affmunqc.net/role/RL72005_2026.xml"},{"c":"72025","n":"Saint-Joseph-du-Lac","r":"Laurentides","m":"MRC Deux-Montagnes","s":4631567,"u":"https://mamh.gouv.qc.ca/role/RM72025.xml"},{"c":"72043","n":"Saint-Placide","r":"Laurentides","m":"MRC Deux-Montagnes","s":1564967,"u":"https://mamh.gouv.qc.ca/role/RM72043.xml"},{"c":"72015","n":"Sainte-Marthe-sur-le-Lac","r":"Laurentides","m":"MRC Deux-Montagnes","s":11759151,"u":"https://donneesouvertes.affmunqc.net/role/RL72015_2026.xml"},{"c":"75040","n":"Prévost","r":"Laurentides","m":"MRC La Rivière-du-Nord","s":8986935,"u":"https://mamh.gouv.qc.ca/role/RM75040.xml"},{"c":"75005","n":"Saint-Colomban","r":"Laurentides","m":"MRC La Rivière-du-Nord","s":12175929,"u":"https://mamh.gouv.qc.ca/role/RM75005.xml"},{"c":"75045","n":"Saint-Hippolyte","r":"Laurentides","m":"MRC La Rivière-du-Nord","s":11462481,"u":"https://mamh.gouv.qc.ca/role/RM75045.xml"},{"c":"75017","n":"Saint-Jérôme","r":"Laurentides","m":"MRC La Rivière-du-Nord","s":39844465,"u":"https://mamh.gouv.qc.ca/role/RM75017.xml"},{"c":"75028","n":"Sainte-Sophie","r":"Laurentides","m":"MRC La Rivière-du-Nord","s":12494904,"u":"https://mamh.gouv.qc.ca/role/RM75028.xml"},{"c":"78070","n":"Amherst","r":"Laurentides","m":"MRC Les Laurentides","s":4267921,"u":"https://mamh.gouv.qc.ca/role/RM78070.xml"},{"c":"78060","n":"Arundel","r":"Laurentides","m":"MRC Les Laurentides","s":940846,"u":"https://mamh.gouv.qc.ca/role/RM78060.xml"},{"c":"78050","n":"Barkmere","r":"Laurentides","m":"MRC Les Laurentides","s":567459,"u":"https://mamh.gouv.qc.ca/role/RM78050.xml"},{"c":"78075","n":"Brébeuf","r":"Laurentides","m":"MRC Les Laurentides","s":1131314,"u":"https://mamh.gouv.qc.ca/role/RM78075.xml"},{"c":"78065","n":"Huberdeau","r":"Laurentides","m":"MRC Les Laurentides","s":1032237,"u":"https://mamh.gouv.qc.ca/role/RM78065.xml"},{"c":"78042","n":"Ivry-sur-le-Lac","r":"Laurentides","m":"MRC Les Laurentides","s":1066979,"u":"https://mamh.gouv.qc.ca/role/RM78042.xml"},{"c":"78115","n":"La Conception","r":"Laurentides","m":"MRC Les Laurentides","s":3295484,"u":"https://mamh.gouv.qc.ca/role/RM78115.xml"},{"c":"78130","n":"La Minerve","r":"Laurentides","m":"MRC Les Laurentides","s":3982465,"u":"https://mamh.gouv.qc.ca/role/RM78130.xml"},{"c":"78120","n":"Labelle","r":"Laurentides","m":"MRC Les Laurentides","s":4169140,"u":"https://mamh.gouv.qc.ca/role/RM78120.xml"},{"c":"78095","n":"Lac-Supérieur","r":"Laurentides","m":"MRC Les Laurentides","s":5365832,"u":"https://mamh.gouv.qc.ca/role/RM78095.xml"},{"c":"78127","n":"Lac-Tremblant-Nord","r":"Laurentides","m":"MRC Les Laurentides","s":411332,"u":"https://mamh.gouv.qc.ca/role/RM78127.xml"},{"c":"78015","n":"Lantier","r":"Laurentides","m":"MRC Les Laurentides","s":2017301,"u":"https://mamh.gouv.qc.ca/role/RM78015.xml"},{"c":"78047","n":"Mont-Blanc","r":"Laurentides","m":"MRC Les Laurentides","s":5545185,"u":"https://mamh.gouv.qc.ca/role/RM78047.xml"},{"c":"78102","n":"Mont-Tremblant","r":"Laurentides","m":"MRC Les Laurentides","s":18682911,"u":"https://mamh.gouv.qc.ca/role/RM78102.xml"},{"c":"78055","n":"Montcalm","r":"Laurentides","m":"MRC Les Laurentides","s":1745101,"u":"https://mamh.gouv.qc.ca/role/RM78055.xml"},{"c":"78032","n":"Sainte-Agathe-des-Monts","r":"Laurentides","m":"MRC Les Laurentides","s":11659169,"u":"https://mamh.gouv.qc.ca/role/RM78032.xml"},{"c":"78020","n":"Sainte-Lucie-des-Laurentides","r":"Laurentides","m":"MRC Les Laurentides","s":3167435,"u":"https://mamh.gouv.qc.ca/role/RM78020.xml"},{"c":"78010","n":"Val-David","r":"Laurentides","m":"MRC Les Laurentides","s":5743173,"u":"https://mamh.gouv.qc.ca/role/RM78010.xml"},{"c":"78100","n":"Val-des-Lacs","r":"Laurentides","m":"MRC Les Laurentides","s":2731243,"u":"https://mamh.gouv.qc.ca/role/RM78100.xml"},{"c":"78005","n":"Val-Morin","r":"Laurentides","m":"MRC Les Laurentides","s":4011624,"u":"https://mamh.gouv.qc.ca/role/RM78005.xml"},{"c":"77011","n":"Estérel","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":1392384,"u":"https://donneesouvertes.affmunqc.net/role/RL77011_2026.xml"},{"c":"77055","n":"Lac-des-Seize-Îles","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":774502,"u":"https://donneesouvertes.affmunqc.net/role/RL77055_2026.xml"},{"c":"77050","n":"Morin-Heights","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":6061652,"u":"https://donneesouvertes.affmunqc.net/role/RL77050_2026.xml"},{"c":"77030","n":"Piedmont","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":4159251,"u":"https://donneesouvertes.affmunqc.net/role/RL77030_2026.xml"},{"c":"77065","n":"Saint-Adolphe-d\'Howard","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":9967520,"u":"https://donneesouvertes.affmunqc.net/role/RL77065_2026.xml"},{"c":"77043","n":"Saint-Sauveur","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":11693832,"u":"https://donneesouvertes.affmunqc.net/role/RL77043_2026.xml"},{"c":"77022","n":"Sainte-Adèle","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":13903720,"u":"https://donneesouvertes.affmunqc.net/role/RL77022_2026.xml"},{"c":"77035","n":"Sainte-Anne-des-Lacs","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":4257525,"u":"https://donneesouvertes.affmunqc.net/role/RL77035_2026.xml"},{"c":"77012","n":"Sainte-Marguerite-du-Lac-Masson","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":6486501,"u":"https://donneesouvertes.affmunqc.net/role/RL77012_2026.xml"},{"c":"77060","n":"Wentworth-Nord","r":"Laurentides","m":"MRC Les Pays-d\'en-Haut","s":6540191,"u":"https://donneesouvertes.affmunqc.net/role/RL77060_2026.xml"},{"c":"73015","n":"Blainville","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":30024250,"u":"https://mamh.gouv.qc.ca/role/RM73015.xml"},{"c":"73030","n":"Bois-des-Filion","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":5267926,"u":"https://mamh.gouv.qc.ca/role/RM73030.xml"},{"c":"73005","n":"Boisbriand","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":13593766,"u":"https://mamh.gouv.qc.ca/role/RM73005.xml"},{"c":"73025","n":"Lorraine","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":5213766,"u":"https://mamh.gouv.qc.ca/role/RM73025.xml"},{"c":"73020","n":"Rosemère","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":7753326,"u":"https://mamh.gouv.qc.ca/role/RM73020.xml"},{"c":"73035","n":"Sainte-Anne-des-Plaines","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":7993547,"u":"https://mamh.gouv.qc.ca/role/RM73035.xml"},{"c":"73010","n":"Sainte-Thérèse","r":"Laurentides","m":"MRC Thérèse-De Blainville","s":11624538,"u":"https://mamh.gouv.qc.ca/role/RM73010.xml"},{"c":"65005","n":"Laval","r":"Laval","m":"","s":223653518,"u":"https://mamh.gouv.qc.ca/role/RM65005.xml"},{"c":"90017","n":"La Bostonnais","r":"Mauricie","m":"","s":889489,"u":"https://mamh.gouv.qc.ca/role/RM90017.xml"},{"c":"90012","n":"La Tuque","r":"Mauricie","m":"","s":14797605,"u":"https://mamh.gouv.qc.ca/role/RM90012.xml"},{"c":"90027","n":"Lac-Édouard","r":"Mauricie","m":"","s":1107239,"u":"https://mamh.gouv.qc.ca/role/RM90027.xml"},{"c":"36033","n":"Shawinigan","r":"Mauricie","m":"","s":24814933,"u":"https://mamh.gouv.qc.ca/role/RM36033.xml"},{"c":"37067","n":"Trois-Rivières","r":"Mauricie","m":"","s":90308305,"u":"https://mamh.gouv.qc.ca/role/RM37067.xml"},{"c":"37210","n":"Batiscan","r":"Mauricie","m":"MRC Des Chenaux","s":1109996,"u":"https://mamh.gouv.qc.ca/role/RM37210.xml"},{"c":"37220","n":"Champlain","r":"Mauricie","m":"MRC Des Chenaux","s":1579368,"u":"https://mamh.gouv.qc.ca/role/RM37220.xml"},{"c":"37235","n":"Notre-Dame-du-Mont-Carmel","r":"Mauricie","m":"MRC Des Chenaux","s":4031473,"u":"https://mamh.gouv.qc.ca/role/RM37235.xml"},{"c":"37225","n":"Saint-Luc-de-Vincennes","r":"Mauricie","m":"MRC Des Chenaux","s":647313,"u":"https://mamh.gouv.qc.ca/role/RM37225.xml"},{"c":"37230","n":"Saint-Maurice","r":"Mauricie","m":"MRC Des Chenaux","s":2312582,"u":"https://mamh.gouv.qc.ca/role/RM37230.xml"},{"c":"37240","n":"Saint-Narcisse","r":"Mauricie","m":"MRC '
    'Des Chenaux","s":1595270,"u":"https://mamh.gouv.qc.ca/role/RM37240.xml"},{"c":"37250","n":"Saint-Prosper-de-Champlain","r":"Mauricie","m":"MRC Des Chenaux","s":1112389,"u":"https://mamh.gouv.qc.ca/role/RM37250.xml"},{"c":"37245","n":"Saint-Stanislas","r":"Mauricie","m":"MRC Des Chenaux","s":1279786,"u":"https://mamh.gouv.qc.ca/role/RM37245.xml"},{"c":"37205","n":"Sainte-Anne-de-la-Pérade","r":"Mauricie","m":"MRC Des Chenaux","s":2040222,"u":"https://mamh.gouv.qc.ca/role/RM37205.xml"},{"c":"37215","n":"Sainte-Geneviève-de-Batiscan","r":"Mauricie","m":"MRC Des Chenaux","s":1303103,"u":"https://mamh.gouv.qc.ca/role/RM37215.xml"},{"c":"51080","n":"Charette","r":"Mauricie","m":"MRC Maskinongé","s":1326085,"u":"https://mamh.gouv.qc.ca/role/RM51080.xml"},{"c":"51015","n":"Louiseville","r":"Mauricie","m":"MRC Maskinongé","s":4929809,"u":"https://mamh.gouv.qc.ca/role/RM51015.xml"},{"c":"51008","n":"Maskinongé","r":"Mauricie","m":"MRC Maskinongé","s":2600176,"u":"https://mamh.gouv.qc.ca/role/RM51008.xml"},{"c":"51065","n":"Saint-Alexis-des-Monts","r":"Mauricie","m":"MRC Maskinongé","s":5895721,"u":"https://mamh.gouv.qc.ca/role/RM51065.xml"},{"c":"51025","n":"Saint-Barnabé","r":"Mauricie","m":"MRC Maskinongé","s":1521547,"u":"https://mamh.gouv.qc.ca/role/RM51025.xml"},{"c":"51085","n":"Saint-Boniface","r":"Mauricie","m":"MRC Maskinongé","s":4373106,"u":"https://mamh.gouv.qc.ca/role/RM51085.xml"},{"c":"51050","n":"Saint-Édouard-de-Maskinongé","r":"Mauricie","m":"MRC Maskinongé","s":1128826,"u":"https://mamh.gouv.qc.ca/role/RM51050.xml"},{"c":"51075","n":"Saint-Élie-de-Caxton","r":"Mauricie","m":"MRC Maskinongé","s":3161076,"u":"https://mamh.gouv.qc.ca/role/RM51075.xml"},{"c":"51090","n":"Saint-Étienne-des-Grès","r":"Mauricie","m":"MRC Maskinongé","s":3967522,"u":"https://mamh.gouv.qc.ca/role/RM51090.xml"},{"c":"51045","n":"Saint-Justin","r":"Mauricie","m":"MRC Maskinongé","s":1664740,"u":"https://mamh.gouv.qc.ca/role/RM51045.xml"},{"c":"51035","n":"Saint-Léon-le-Grand","r":"Mauricie","m":"MRC Maskinongé","s":1377284,"u":"https://mamh.gouv.qc.ca/role/RM51035.xml"},{"c":"51070","n":"Saint-Mathieu-du-Parc","r":"Mauricie","m":"MRC Maskinongé","s":3846786,"u":"https://mamh.gouv.qc.ca/role/RM51070.xml"},{"c":"51060","n":"Saint-Paulin","r":"Mauricie","m":"MRC Maskinongé","s":1887336,"u":"https://mamh.gouv.qc.ca/role/RM51060.xml"},{"c":"51030","n":"Saint-Sévère","r":"Mauricie","m":"MRC Maskinongé","s":525329,"u":"https://mamh.gouv.qc.ca/role/RM51030.xml"},{"c":"51055","n":"Sainte-Angèle-de-Prémont","r":"Mauricie","m":"MRC Maskinongé","s":932060,"u":"https://mamh.gouv.qc.ca/role/RM51055.xml"},{"c":"51040","n":"Sainte-Ursule","r":"Mauricie","m":"MRC Maskinongé","s":1664896,"u":"https://mamh.gouv.qc.ca/role/RM51040.xml"},{"c":"51020","n":"Yamachiche","r":"Mauricie","m":"MRC Maskinongé","s":3226278,"u":"https://mamh.gouv.qc.ca/role/RM51020.xml"},{"c":"35040","n":"Grandes-Piles","r":"Mauricie","m":"MRC Mékinac","s":1074992,"u":"https://mamh.gouv.qc.ca/role/RM35040.xml"},{"c":"35035","n":"Hérouxville","r":"Mauricie","m":"MRC Mékinac","s":1446360,"u":"https://mamh.gouv.qc.ca/role/RM35035.xml"},{"c":"35010","n":"Lac-aux-Sables","r":"Mauricie","m":"MRC Mékinac","s":3113377,"u":"https://mamh.gouv.qc.ca/role/RM35010.xml"},{"c":"35005","n":"Notre-Dame-de-Montauban","r":"Mauricie","m":"MRC Mékinac","s":2403795,"u":"https://mamh.gouv.qc.ca/role/RM35005.xml"},{"c":"35015","n":"Saint-Adelphe","r":"Mauricie","m":"MRC Mékinac","s":1592544,"u":"https://mamh.gouv.qc.ca/role/RM35015.xml"},{"c":"35045","n":"Saint-Roch-de-Mékinac","r":"Mauricie","m":"MRC Mékinac","s":964943,"u":"https://mamh.gouv.qc.ca/role/RM35045.xml"},{"c":"35020","n":"Saint-Séverin","r":"Mauricie","m":"MRC Mékinac","s":992599,"u":"https://mamh.gouv.qc.ca/role/RM35020.xml"},{"c":"35027","n":"Saint-Tite","r":"Mauricie","m":"MRC Mékinac","s":3607436,"u":"https://mamh.gouv.qc.ca/role/RM35027.xml"},{"c":"35050","n":"Sainte-Thècle","r":"Mauricie","m":"MRC Mékinac","s":3079767,"u":"https://mamh.gouv.qc.ca/role/RM35050.xml"},{"c":"35055","n":"Trois-Rives","r":"Mauricie","m":"MRC Mékinac","s":1871745,"u":"https://mamh.gouv.qc.ca/role/RM35055.xml"},{"c":"58033","n":"Boucherville","r":"Montérégie","m":"","s":28595615,"u":"https://donneesouvertes.affmunqc.net/role/RL58033_2026.xml"},{"c":"58007","n":"Brossard","r":"Montérégie","m":"","s":60412341,"u":"https://donneesouvertes.affmunqc.net/role/RL58007_2026.xml"},{"c":"58227","n":"Longueuil","r":"Montérégie","m":"","s":124757279,"u":"https://donneesouvertes.affmunqc.net/role/RL58227_2026.xml"},{"c":"58037","n":"Saint-Bruno-de-Montarville","r":"Montérégie","m":"","s":15770841,"u":"https://donneesouvertes.affmunqc.net/role/RL58037_2026.xml"},{"c":"58012","n":"Saint-Lambert","r":"Montérégie","m":"","s":12860184,"u":"https://donneesouvertes.affmunqc.net/role/RL58012_2026.xml"},{"c":"48028","n":"Acton Vale","r":"Montérégie","m":"MRC Acton","s":5220057,"u":"https://mamh.gouv.qc.ca/role/RM48028.xml"},{"c":"48005","n":"Béthanie","r":"Montérégie","m":"MRC Acton","s":480568,"u":"https://mamh.gouv.qc.ca/role/RM48005.xml"},{"c":"48015","n":"Roxton","r":"Montérégie","m":"MRC Acton","s":1484748,"u":"https://mamh.gouv.qc.ca/role/RM48015.xml"},{"c":"48010","n":"Roxton Falls","r":"Montérégie","m":"MRC Acton","s":950408,"u":"https://mamh.gouv.qc.ca/role/RM48010.xml"},{"c":"48050","n":"Saint-Nazaire-d\'Acton","r":"Montérégie","m":"MRC Acton","s":1057335,"u":"https://mamh.gouv.qc.ca/role/RM48050.xml"},{"c":"48045","n":"Saint-Théodore-d\'Acton","r":"Montérégie","m":"MRC Acton","s":1557352,"u":"https://mamh.gouv.qc.ca/role/RM48045.xml"},{"c":"48020","n":"Sainte-Christine","r":"Montérégie","m":"MRC Acton","s":1069710,"u":"https://mamh.gouv.qc.ca/role/RM48020.xml"},{"c":"48038","n":"Upton","r":"Montérégie","m":"MRC Acton","s":1842628,"u":"https://mamh.gouv.qc.ca/role/RM48038.xml"},{"c":"70022","n":"Beauharnois","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":8323334,"u":"https://mamh.gouv.qc.ca/role/RM70022.xml"},{"c":"70030","n":"Saint-Étienne-de-Beauharnois","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":935333,"u":"https://mamh.gouv.qc.ca/role/RM70030.xml"},{"c":"70035","n":"Saint-Louis-de-Gonzague","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":2129975,"u":"https://mamh.gouv.qc.ca/role/RM70035.xml"},{"c":"70040","n":"Saint-Stanislas-de-Kostka","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":2101010,"u":"https://mamh.gouv.qc.ca/role/RM70040.xml"},{"c":"70005","n":"Saint-Urbain-Premier","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":1299882,"u":"https://mamh.gouv.qc.ca/role/RM70005.xml"},{"c":"70012","n":"Sainte-Martine","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":3674180,"u":"https://mamh.gouv.qc.ca/role/RM70012.xml"},{"c":"70052","n":"Salaberry-de-Valleyfield","r":"Montérégie","m":"MRC Beauharnois-Salaberry","s":25468640,"u":"https://mamh.gouv.qc.ca/role/RM70052.xml"},{"c":"57040","n":"Beloeil","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":12654244,"u":"https://mamh.gouv.qc.ca/role/RM57040.xml"},{"c":"57010","n":"Carignan","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":9034036,"u":"https://mamh.gouv.qc.ca/role/RM57010.xml"},{"c":"57005","n":"Chambly","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":17075799,"u":"https://mamh.gouv.qc.ca/role/RM57005.xml"},{"c":"57025","n":"McMasterville","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":2690594,"u":"https://mamh.gouv.qc.ca/role/RM57025.xml"},{"c":"57035","n":"Mont-Saint-Hilaire","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":11701937,"u":"https://mamh.gouv.qc.ca/role/RM57035.xml"},{"c":"57030","n":"Otterburn Park","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":5001592,"u":"https://donneesouvertes.affmunqc.net/role/RL57030_2026.xml"},{"c":"57075","n":"Saint-Antoine-sur-Richelieu","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":1717933,"u":"https://mamh.gouv.qc.ca/role/RM57075.xml"},{"c":"57020","n":"Saint-Basile-le-Grand","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":13'
    '916213,"u":"https://mamh.gouv.qc.ca/role/RM57020.xml"},{"c":"57057","n":"Saint-Charles-sur-Richelieu","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":1795240,"u":"https://mamh.gouv.qc.ca/role/RM57057.xml"},{"c":"57068","n":"Saint-Denis-sur-Richelieu","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":2227385,"u":"https://mamh.gouv.qc.ca/role/RM57068.xml"},{"c":"57033","n":"Saint-Jean-Baptiste","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":2717054,"u":"https://mamh.gouv.qc.ca/role/RM57033.xml"},{"c":"57050","n":"Saint-Marc-sur-Richelieu","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":1889569,"u":"https://mamh.gouv.qc.ca/role/RM57050.xml"},{"c":"57045","n":"Saint-Mathieu-de-Beloeil","r":"Montérégie","m":"MRC La Vallée-du-Richelieu","s":2418254,"u":"https://mamh.gouv.qc.ca/role/RM57045.xml"},{"c":"56010","n":"Clarenceville","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1433437,"u":"https://mamh.gouv.qc.ca/role/RM56010.xml"},{"c":"56042","n":"Henryville","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1229888,"u":"https://mamh.gouv.qc.ca/role/RM56042.xml"},{"c":"56023","n":"Lacolle","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1821864,"u":"https://mamh.gouv.qc.ca/role/RM56023.xml"},{"c":"56097","n":"Mont-Saint-Grégoire","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1962138,"u":"https://mamh.gouv.qc.ca/role/RM56097.xml"},{"c":"56015","n":"Noyan","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1488891,"u":"https://mamh.gouv.qc.ca/role/RM56015.xml"},{"c":"56055","n":"Saint-Alexandre","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1602855,"u":"https://mamh.gouv.qc.ca/role/RM56055.xml"},{"c":"56065","n":"Saint-Blaise-sur-Richelieu","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1576853,"u":"https://mamh.gouv.qc.ca/role/RM56065.xml"},{"c":"56083","n":"Saint-Jean-sur-Richelieu","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":49984048,"u":"https://mamh.gouv.qc.ca/role/RM56083.xml"},{"c":"56035","n":"Saint-Paul-de-l\'Île-aux-Noix","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1586829,"u":"https://mamh.gouv.qc.ca/role/RM56035.xml"},{"c":"56050","n":"Saint-Sébastien","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":693636,"u":"https://mamh.gouv.qc.ca/role/RM56050.xml"},{"c":"56030","n":"Saint-Valentin","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":418130,"u":"https://mamh.gouv.qc.ca/role/RM56030.xml"},{"c":"56060","n":"Sainte-Anne-de-Sabrevois","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1417670,"u":"https://mamh.gouv.qc.ca/role/RM56060.xml"},{"c":"56105","n":"Sainte-Brigide-d\'Iberville","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1057506,"u":"https://mamh.gouv.qc.ca/role/RM56105.xml"},{"c":"56005","n":"Venise-en-Québec","r":"Montérégie","m":"MRC Le Haut-Richelieu","s":1858300,"u":"https://mamh.gouv.qc.ca/role/RM56005.xml"},{"c":"69075","n":"Dundee","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":641318,"u":"https://mamh.gouv.qc.ca/role/RM69075.xml"},{"c":"69050","n":"Elgin","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":578206,"u":"https://mamh.gouv.qc.ca/role/RM69050.xml"},{"c":"69010","n":"Franklin","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":2418149,"u":"https://mamh.gouv.qc.ca/role/RM69010.xml"},{"c":"69060","n":"Godmanchester","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":1374340,"u":"https://mamh.gouv.qc.ca/role/RM69060.xml"},{"c":"69005","n":"Havelock","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":976608,"u":"https://mamh.gouv.qc.ca/role/RM69005.xml"},{"c":"69045","n":"Hinchinbrooke","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":2359289,"u":"https://mamh.gouv.qc.ca/role/RM69045.xml"},{"c":"69025","n":"Howick","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":421172,"u":"https://mamh.gouv.qc.ca/role/RM69025.xml"},{"c":"69055","n":"Huntingdon","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":1739398,"u":"https://mamh.gouv.qc.ca/role/RM69055.xml"},{"c":"69037","n":"Ormstown","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":2768065,"u":"https://mamh.gouv.qc.ca/role/RM69037.xml"},{"c":"69070","n":"Saint-Anicet","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":3276769,"u":"https://mamh.gouv.qc.ca/role/RM69070.xml"},{"c":"69017","n":"Saint-Chrysostome","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":1996270,"u":"https://mamh.gouv.qc.ca/role/RM69017.xml"},{"c":"69065","n":"Sainte-Barbe","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":1529619,"u":"https://mamh.gouv.qc.ca/role/RM69065.xml"},{"c":"69030","n":"Très-Saint-Sacrement","r":"Montérégie","m":"MRC Le Haut-Saint-Laurent","s":1161188,"u":"https://mamh.gouv.qc.ca/role/RM69030.xml"},{"c":"68010","n":"Hemmingford","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":506286,"u":"https://mamh.gouv.qc.ca/role/RM68010.xml"},{"c":"68015","n":"Hemmingford","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":2021353,"u":"https://mamh.gouv.qc.ca/role/RM68015.xml"},{"c":"68030","n":"Napierville","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1888129,"u":"https://mamh.gouv.qc.ca/role/RM68030.xml"},{"c":"68005","n":"Saint-Bernard-de-Lacolle","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1791934,"u":"https://mamh.gouv.qc.ca/role/RM68005.xml"},{"c":"68035","n":"Saint-Cyprien-de-Napierville","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1644627,"u":"https://mamh.gouv.qc.ca/role/RM68035.xml"},{"c":"68045","n":"Saint-Édouard","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1321501,"u":"https://mamh.gouv.qc.ca/role/RM68045.xml"},{"c":"68040","n":"Saint-Jacques-le-Mineur","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1693787,"u":"https://mamh.gouv.qc.ca/role/RM68040.xml"},{"c":"68050","n":"Saint-Michel","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":2159773,"u":"https://mamh.gouv.qc.ca/role/RM68050.xml"},{"c":"68025","n":"Saint-Patrice-de-Sherrington","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1740949,"u":"https://mamh.gouv.qc.ca/role/RM68025.xml"},{"c":"68055","n":"Saint-Rémi","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":4510852,"u":"https://mamh.gouv.qc.ca/role/RM68055.xml"},{"c":"68020","n":"Sainte-Clotilde","r":"Montérégie","m":"MRC Les Jardins-de-Napierville","s":1868818,"u":"https://mamh.gouv.qc.ca/role/RM68020.xml"},{"c":"54035","n":"La Présentation","r":"Montérégie","m":"MRC Les Maskoutains","s":2367297,"u":"https://mamh.gouv.qc.ca/role/RM54035.xml"},{"c":"54105","n":"Saint-Barnabé-Sud","r":"Montérégie","m":"MRC Les Maskoutains","s":991937,"u":"https://mamh.gouv.qc.ca/role/RM54105.xml"},{"c":"54115","n":"Saint-Bernard-de-Michaudville","r":"Montérégie","m":"MRC Les Maskoutains","s":918671,"u":"https://mamh.gouv.qc.ca/role/RM54115.xml"},{"c":"54017","n":"Saint-Damase","r":"Montérégie","m":"MRC Les Maskoutains","s":2291763,"u":"https://mamh.gouv.qc.ca/role/RM54017.xml"},{"c":"54060","n":"Saint-Dominique","r":"Montérégie","m":"MRC Les Maskoutains","s":2105746,"u":"https://mamh.gouv.qc.ca/role/RM54060.xml"},{"c":"54100","n":"Saint-Hugues","r":"Montérégie","m":"MRC Les Maskoutains","s":1557008,"u":"https://mamh.gouv.qc.ca/role/RM54100.xml"},{"c":"54048","n":"Saint-Hyacinthe","r":"Montérégie","m":"MRC Les Maskoutains","s":25833442,"u":"https://mamh.gouv.qc.ca/role/RM54048.xml"},{"c":"54110","n":"Saint-Jude","r":"Montérégie","m":"MRC Les Maskoutains","s":1531131,"u":"https://mamh.gouv.qc.ca/role/RM54110.xml"},{"c":"54072","n":"Saint-Liboire","r":"Montérégie","m":"MRC Les Maskoutains","s":2220471,"u":"https://mamh.gouv.qc.ca/role/RM54072.xml"},{"c":"54120","n":"Saint-Louis","r":"Montérégie","m":"MRC Les Maskoutains","s":991055,"u":"https://mamh.gouv.qc.ca/role/RM54120.xml"},{"c":"54125","n":"Saint-Marcel-de-Richelieu","r":"Montérégie","m":"MRC Les Maskoutains","s":874149,"u":"https://mamh.gouv.qc.ca/role/RM54125.xml"},{"c":"54008","n":"Saint-Pie","r":"Montérégie","m":"MRC Les Maskoutains","s":4354675,"u":"https://mamh.gouv.qc.ca/role/RM54008.xml"},{"c":"54090","n":"Saint-Simon","r":"Montérégie","m":"MRC Le'
    's Maskoutains","s":1408396,"u":"https://mamh.gouv.qc.ca/role/RM54090.xml"},{"c":"54065","n":"Saint-Valérien-de-Milton","r":"Montérégie","m":"MRC Les Maskoutains","s":1888472,"u":"https://mamh.gouv.qc.ca/role/RM54065.xml"},{"c":"54095","n":"Sainte-Hélène-de-Bagot","r":"Montérégie","m":"MRC Les Maskoutains","s":1616943,"u":"https://mamh.gouv.qc.ca/role/RM54095.xml"},{"c":"54025","n":"Sainte-Madeleine","r":"Montérégie","m":"MRC Les Maskoutains","s":1169472,"u":"https://mamh.gouv.qc.ca/role/RM54025.xml"},{"c":"54030","n":"Sainte-Marie-Madeleine","r":"Montérégie","m":"MRC Les Maskoutains","s":2128447,"u":"https://mamh.gouv.qc.ca/role/RM54030.xml"},{"c":"59030","n":"Calixa-Lavallée","r":"Montérégie","m":"MRC Marguerite-D\'Youville","s":645514,"u":"https://mamh.gouv.qc.ca/role/RM59030.xml"},{"c":"59035","n":"Contrecoeur","r":"Montérégie","m":"MRC Marguerite-D\'Youville","s":6906339,"u":"https://mamh.gouv.qc.ca/role/RM59035.xml"},{"c":"59015","n":"Saint-Amable","r":"Montérégie","m":"MRC Marguerite-D\'Youville","s":7542667,"u":"https://mamh.gouv.qc.ca/role/RM59015.xml"},{"c":"59010","n":"Sainte-Julie","r":"Montérégie","m":"MRC Marguerite-D\'Youville","s":15618096,"u":"https://mamh.gouv.qc.ca/role/RM59010.xml"},{"c":"59020","n":"Varennes","r":"Montérégie","m":"MRC Marguerite-D\'Youville","s":11688817,"u":"https://mamh.gouv.qc.ca/role/RM59020.xml"},{"c":"59025","n":"Verchères","r":"Montérégie","m":"MRC Marguerite-D\'Youville","s":3770104,"u":"https://mamh.gouv.qc.ca/role/RM59025.xml"},{"c":"53010","n":"Massueville","r":"Montérégie","m":"MRC Pierre-De Saurel","s":403427,"u":"https://mamh.gouv.qc.ca/role/RM53010.xml"},{"c":"53015","n":"Saint-Aimé","r":"Montérégie","m":"MRC Pierre-De Saurel","s":809470,"u":"https://mamh.gouv.qc.ca/role/RM53015.xml"},{"c":"53005","n":"Saint-David","r":"Montérégie","m":"MRC Pierre-De Saurel","s":1373736,"u":"https://mamh.gouv.qc.ca/role/RM53005.xml"},{"c":"53085","n":"Saint-Gérard-Majella","r":"Montérégie","m":"MRC Pierre-De Saurel","s":590905,"u":"https://mamh.gouv.qc.ca/role/RM53085.xml"},{"c":"53050","n":"Saint-Joseph-de-Sorel","r":"Montérégie","m":"MRC Pierre-De Saurel","s":824680,"u":"https://mamh.gouv.qc.ca/role/RM53050.xml"},{"c":"53032","n":"Saint-Ours","r":"Montérégie","m":"MRC Pierre-De Saurel","s":1841107,"u":"https://mamh.gouv.qc.ca/role/RM53032.xml"},{"c":"53020","n":"Saint-Robert","r":"Montérégie","m":"MRC Pierre-De Saurel","s":1884461,"u":"https://mamh.gouv.qc.ca/role/RM53020.xml"},{"c":"53040","n":"Saint-Roch-de-Richelieu","r":"Montérégie","m":"MRC Pierre-De Saurel","s":2347539,"u":"https://mamh.gouv.qc.ca/role/RM53040.xml"},{"c":"53065","n":"Sainte-Anne-de-Sorel","r":"Montérégie","m":"MRC Pierre-De Saurel","s":3378772,"u":"https://mamh.gouv.qc.ca/role/RM53065.xml"},{"c":"53025","n":"Sainte-Victoire-de-Sorel","r":"Montérégie","m":"MRC Pierre-De Saurel","s":2438459,"u":"https://mamh.gouv.qc.ca/role/RM53025.xml"},{"c":"53052","n":"Sorel-Tracy","r":"Montérégie","m":"MRC Pierre-De Saurel","s":20262490,"u":"https://donneesouvertes.affmunqc.net/role/RL53052_2026.xml"},{"c":"53072","n":"Yamaska","r":"Montérégie","m":"MRC Pierre-De Saurel","s":2610605,"u":"https://mamh.gouv.qc.ca/role/RM53072.xml"},{"c":"67020","n":"Candiac","r":"Montérégie","m":"MRC Roussillon","s":11756926,"u":"https://mamh.gouv.qc.ca/role/RM67020.xml"},{"c":"67050","n":"Châteauguay","r":"Montérégie","m":"MRC Roussillon","s":20049738,"u":"https://mamh.gouv.qc.ca/role/RM67050.xml"},{"c":"67025","n":"Delson","r":"Montérégie","m":"MRC Roussillon","s":4210932,"u":"https://mamh.gouv.qc.ca/role/RM67025.xml"},{"c":"67015","n":"La Prairie","r":"Montérégie","m":"MRC Roussillon","s":14238022,"u":"https://donneesouvertes.affmunqc.net/role/RL67015_2026.xml"},{"c":"67055","n":"Léry","r":"Montérégie","m":"MRC Roussillon","s":2110577,"u":"https://mamh.gouv.qc.ca/role/RM67055.xml"},{"c":"67045","n":"Mercier","r":"Montérégie","m":"MRC Roussillon","s":8237344,"u":"https://mamh.gouv.qc.ca/role/RM67045.xml"},{"c":"67035","n":"Saint-Constant","r":"Montérégie","m":"MRC Roussillon","s":15103511,"u":"https://donneesouvertes.affmunqc.net/role/RL67035_2026.xml"},{"c":"67040","n":"Saint-Isidore","r":"Montérégie","m":"MRC Roussillon","s":2216765,"u":"https://mamh.gouv.qc.ca/role/RM67040.xml"},{"c":"67005","n":"Saint-Mathieu","r":"Montérégie","m":"MRC Roussillon","s":1852979,"u":"https://mamh.gouv.qc.ca/role/RM67005.xml"},{"c":"67010","n":"Saint-Philippe","r":"Montérégie","m":"MRC Roussillon","s":6776701,"u":"https://mamh.gouv.qc.ca/role/RM67010.xml"},{"c":"67030","n":"Sainte-Catherine","r":"Montérégie","m":"MRC Roussillon","s":8552711,"u":"https://donneesouvertes.affmunqc.net/role/RL67030_2026.xml"},{"c":"55008","n":"Ange-Gardien","r":"Montérégie","m":"MRC Rouville","s":2582190,"u":"https://mamh.gouv.qc.ca/role/RM55008.xml"},{"c":"55048","n":"Marieville","r":"Montérégie","m":"MRC Rouville","s":6075068,"u":"https://mamh.gouv.qc.ca/role/RM55048.xml"},{"c":"55057","n":"Richelieu","r":"Montérégie","m":"MRC Rouville","s":3103460,"u":"https://mamh.gouv.qc.ca/role/RM55057.xml"},{"c":"55037","n":"Rougemont","r":"Montérégie","m":"MRC Rouville","s":2274441,"u":"https://mamh.gouv.qc.ca/role/RM55037.xml"},{"c":"55023","n":"Saint-Césaire","r":"Montérégie","m":"MRC Rouville","s":3608857,"u":"https://mamh.gouv.qc.ca/role/RM55023.xml"},{"c":"55065","n":"Saint-Mathias-sur-Richelieu","r":"Montérégie","m":"MRC Rouville","s":3057240,"u":"https://mamh.gouv.qc.ca/role/RM55065.xml"},{"c":"55015","n":"Saint-Paul-d\'Abbotsford","r":"Montérégie","m":"MRC Rouville","s":2624054,"u":"https://mamh.gouv.qc.ca/role/RM55015.xml"},{"c":"55030","n":"Sainte-Angèle-de-Monnoir","r":"Montérégie","m":"MRC Rouville","s":1410106,"u":"https://mamh.gouv.qc.ca/role/RM55030.xml"},{"c":"71040","n":"Coteau-du-Lac","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":4783812,"u":"https://mamh.gouv.qc.ca/role/RM71040.xml"},{"c":"71100","n":"Hudson","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":4030988,"u":"https://mamh.gouv.qc.ca/role/RM71100.xml"},{"c":"71095","n":"L\'Île-Cadieux","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":123037,"u":"https://mamh.gouv.qc.ca/role/RM71095.xml"},{"c":"71060","n":"L\'Île-Perrot","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":6057208,"u":"https://mamh.gouv.qc.ca/role/RM71060.xml"},{"c":"71050","n":"Les Cèdres","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":5173523,"u":"https://mamh.gouv.qc.ca/role/RM71050.xml"},{"c":"71033","n":"Les Coteaux","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":3318825,"u":"https://mamh.gouv.qc.ca/role/RM71033.xml"},{"c":"71065","n":"Notre-Dame-de-l\'Île-Perrot","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":6797050,"u":"https://mamh.gouv.qc.ca/role/RM71065.xml"},{"c":"71070","n":"Pincourt","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":7732388,"u":"https://mamh.gouv.qc.ca/role/RM71070.xml"},{"c":"71055","n":"Pointe-des-Cascades","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":1098733,"u":"https://mamh.gouv.qc.ca/role/RM71055.xml"},{"c":"71140","n":"Pointe-Fortune","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":601042,"u":"https://mamh.gouv.qc.ca/role/RM71140.xml"},{"c":"71133","n":"Rigaud","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":6463250,"u":"https://mamh.gouv.qc.ca/role/RM71133.xml"},{"c":"71005","n":"Rivière-Beaudette","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":2175339,"u":"https://mamh.gouv.qc.ca/role/RM71005.xml"},{"c":"71045","n":"Saint-Clet","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":1534401,"u":"https://mamh.gouv.qc.ca/role/RM71045.xml"},{"c":"71105","n":"Saint-Lazare","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":13029716,"u":"https://mamh.gouv.qc.ca/role/RM71105.xml"},{"c":"71020","n":"Saint-Polycarpe","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":2129259,"u":"https://mamh.gouv.qc.ca/role/RM71020.xml"},{"c":"71015","n":"Saint-Télesphore","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":1135947,"u":"https://mamh.gouv.qc.ca/role/RM71015.xml"},{"c":"71025","n":"Saint-Zotique","r":"Montérégie","m":"MRC '
    'Vaudreuil-Soulanges","s":6099770,"u":"https://mamh.gouv.qc.ca/role/RM71025.xml"},{"c":"71115","n":"Sainte-Justine-de-Newton","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":1654741,"u":"https://mamh.gouv.qc.ca/role/RM71115.xml"},{"c":"71110","n":"Sainte-Marthe","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":1518699,"u":"https://mamh.gouv.qc.ca/role/RM71110.xml"},{"c":"71075","n":"Terrasse-Vaudreuil","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":955647,"u":"https://mamh.gouv.qc.ca/role/RM71075.xml"},{"c":"71125","n":"Très-Saint-Rédempteur","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":982725,"u":"https://mamh.gouv.qc.ca/role/RM71125.xml"},{"c":"71083","n":"Vaudreuil-Dorion","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":23625130,"u":"https://donneesouvertes.affmunqc.net/role/RL71083_2026.xml"},{"c":"71090","n":"Vaudreuil-sur-le-Lac","r":"Montérégie","m":"MRC Vaudreuil-Soulanges","s":796756,"u":"https://mamh.gouv.qc.ca/role/RM71090.xml"},{"c":"66112","n":"Baie-D\'Urfé","r":"Montréal","m":"","s":2205592,"u":"https://mamh.gouv.qc.ca/role/RM66112.xml"},{"c":"66107","n":"Beaconsfield","r":"Montréal","m":"","s":9739859,"u":"https://mamh.gouv.qc.ca/role/RM66107.xml"},{"c":"66058","n":"Côte-Saint-Luc","r":"Montréal","m":"","s":11997261,"u":"https://mamh.gouv.qc.ca/role/RM66058.xml"},{"c":"66142","n":"Dollard-des-Ormeaux","r":"Montréal","m":"","s":21501136,"u":"https://mamh.gouv.qc.ca/role/RM66142.xml"},{"c":"66087","n":"Dorval","r":"Montréal","m":"","s":10315523,"u":"https://mamh.gouv.qc.ca/role/RM66087.xml"},{"c":"66062","n":"Hampstead","r":"Montréal","m":"","s":2645348,"u":"https://mamh.gouv.qc.ca/role/RM66062.xml"},{"c":"66102","n":"Kirkland","r":"Montréal","m":"","s":10118008,"u":"https://mamh.gouv.qc.ca/role/RM66102.xml"},{"c":"66092","n":"L\'Île-Dorval","r":"Montréal","m":"","s":107152,"u":"https://mamh.gouv.qc.ca/role/RM66092.xml"},{"c":"66072","n":"Mont-Royal","r":"Montréal","m":"","s":8996792,"u":"https://mamh.gouv.qc.ca/role/RM66072.xml"},{"c":"66023","n":"Montréal","r":"Montréal","m":"","s":642297805,"u":"https://mamh.gouv.qc.ca/role/RM66023.xml"},{"c":"66007","n":"Montréal-Est","r":"Montréal","m":"","s":1955093,"u":"https://mamh.gouv.qc.ca/role/RM66007.xml"},{"c":"66047","n":"Montréal-Ouest","r":"Montréal","m":"","s":2377618,"u":"https://mamh.gouv.qc.ca/role/RM66047.xml"},{"c":"66097","n":"Pointe-Claire","r":"Montréal","m":"","s":17050905,"u":"https://mamh.gouv.qc.ca/role/RM66097.xml"},{"c":"66117","n":"Sainte-Anne-de-Bellevue","r":"Montréal","m":"","s":2405472,"u":"https://mamh.gouv.qc.ca/role/RM66117.xml"},{"c":"66127","n":"Senneville","r":"Montréal","m":"","s":732866,"u":"https://mamh.gouv.qc.ca/role/RM66127.xml"},{"c":"66032","n":"Westmount","r":"Montréal","m":"","s":7868307,"u":"https://mamh.gouv.qc.ca/role/RM66032.xml"},{"c":"99020","n":"Chapais","r":"Nord-du-Québec","m":"","s":1095175,"u":"https://mamh.gouv.qc.ca/role/RM99020.xml"},{"c":"99025","n":"Chibougamau","r":"Nord-du-Québec","m":"","s":4385454,"u":"https://mamh.gouv.qc.ca/role/RM99025.xml"},{"c":"99060","n":"Eeyou Istchee Baie-James","r":"Nord-du-Québec","m":"","s":3277274,"u":"https://mamh.gouv.qc.ca/role/RM99060.xml"},{"c":"99005","n":"Lebel-sur-Quévillon","r":"Nord-du-Québec","m":"","s":1566239,"u":"https://mamh.gouv.qc.ca/role/RM99005.xml"},{"c":"99015","n":"Matagami","r":"Nord-du-Québec","m":"","s":1475899,"u":"https://donneesouvertes.affmunqc.net/role/RL99015_2026.xml"},{"c":"81017","n":"Gatineau","r":"Outaouais","m":"","s":132007950,"u":"https://donneesouvertes.affmunqc.net/role/RL81017_2026.xml"},{"c":"83090","n":"Aumond","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":1588997,"u":"https://mamh.gouv.qc.ca/role/RM83090.xml"},{"c":"83045","n":"Blue Sea","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2254415,"u":"https://mamh.gouv.qc.ca/role/RM83045.xml"},{"c":"83085","n":"Bois-Franc","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":517520,"u":"https://mamh.gouv.qc.ca/role/RM83085.xml"},{"c":"83050","n":"Bouchette","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":1907055,"u":"https://mamh.gouv.qc.ca/role/RM83050.xml"},{"c":"83040","n":"Cayamant","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2481453,"u":"https://mamh.gouv.qc.ca/role/RM83040.xml"},{"c":"83070","n":"Déléage","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2187871,"u":"https://mamh.gouv.qc.ca/role/RM83070.xml"},{"c":"83005","n":"Denholm","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":1420124,"u":"https://mamh.gouv.qc.ca/role/RM83005.xml"},{"c":"83075","n":"Egan-Sud","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":591322,"u":"https://mamh.gouv.qc.ca/role/RM83075.xml"},{"c":"83032","n":"Gracefield","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":4959865,"u":"https://mamh.gouv.qc.ca/role/RM83032.xml"},{"c":"83095","n":"Grand-Remous","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":1851772,"u":"https://mamh.gouv.qc.ca/role/RM83095.xml"},{"c":"83015","n":"Kazabazua","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2479257,"u":"https://mamh.gouv.qc.ca/role/RM83015.xml"},{"c":"83020","n":"Lac-Sainte-Marie","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":3349793,"u":"https://mamh.gouv.qc.ca/role/RM83020.xml"},{"c":"83010","n":"Low","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2299017,"u":"https://mamh.gouv.qc.ca/role/RM83010.xml"},{"c":"83065","n":"Maniwaki","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2449270,"u":"https://mamh.gouv.qc.ca/role/RM83065.xml"},{"c":"83060","n":"Messines","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":2563652,"u":"https://mamh.gouv.qc.ca/role/RM83060.xml"},{"c":"83088","n":"Montcerf-Lytton","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":1081375,"u":"https://mamh.gouv.qc.ca/role/RM83088.xml"},{"c":"83055","n":"Sainte-Thérèse-de-la-Gatineau","r":"Outaouais","m":"MRC La Vallée-de-la-Gatineau","s":1736259,"u":"https://mamh.gouv.qc.ca/role/RM83055.xml"},{"c":"82020","n":"Cantley","r":"Outaouais","m":"MRC Les Collines-de-l\'Outaouais","s":7988922,"u":"https://mamh.gouv.qc.ca/role/RM82020.xml"},{"c":"82025","n":"Chelsea","r":"Outaouais","m":"MRC Les Collines-de-l\'Outaouais","s":6844958,"u":"https://mamh.gouv.qc.ca/role/RM82025.xml"},{"c":"82005","n":"L\'Ange-Gardien","r":"Outaouais","m":"MRC Les Collines-de-l\'Outaouais","s":5511881,"u":"https://mamh.gouv.qc.ca/role/RM82005.xml"},{"c":"82035","n":"La Pêche","r":"Outaouais","m":"MRC Les Collines-de-l\'Outaouais","s":11771913,"u":"https://mamh.gouv.qc.ca/role/RM82035.xml"},{"c":"82030","n":"Pontiac","r":"Outaouais","m":"MRC Les Collines-de-l\'Outaouais","s":6252226,"u":"https://mamh.gouv.qc.ca/role/RM82030.xml"},{"c":"82015","n":"Val-des-Monts","r":"Outaouais","m":"MRC Les Collines-de-l\'Outaouais","s":15615102,"u":"https://mamh.gouv.qc.ca/role/RM82015.xml"},{"c":"80115","n":"Boileau","r":"Outaouais","m":"MRC Papineau","s":913536,"u":"https://mamh.gouv.qc.ca/role/RM80115.xml"},{"c":"80145","n":"Bowman","r":"Outaouais","m":"MRC Papineau","s":1191350,"u":"https://mamh.gouv.qc.ca/role/RM80145.xml"},{"c":"80103","n":"Chénéville","r":"Outaouais","m":"MRC Papineau","s":1009362,"u":"https://mamh.gouv.qc.ca/role/RM80103.xml"},{"c":"80135","n":"Duhamel","r":"Outaouais","m":"MRC Papineau","s":1754076,"u":"https://mamh.gouv.qc.ca/role/RM80135.xml"},{"c":"80005","n":"Fassett","r":"Outaouais","m":"MRC Papineau","s":479077,"u":"https://mamh.gouv.qc.ca/role/RM80005.xml"},{"c":"80130","n":"Lac-des-Plages","r":"Outaouais","m":"MRC Papineau","s":1265272,"u":"https://mamh.gouv.qc.ca/role/RM80130.xml"},{"c":"80095","n":"Lac-Simon","r":"Outaouais","m":"MRC Papineau","s":2741735,"u":"https://mamh.gouv.qc.ca/role/RM80095.xml"},{"c":"80055","n":"Lochaber","r":"Outaouais","m":"MRC Papineau","s":438036,"u":"https://mamh.gouv.qc.ca/role/RM80055.xml"},{"c":"80060","n":"Lochaber-Partie-Ouest","r":"Outaouais","m":"MRC Papineau","s":657688,"u":"https://mamh.gouv.qc.ca/role/RM80060.xml"},{"c":"80065","n":"Mayo","r":"Outaouais","m":"MRC Papineau","s":7'
    '50274,"u":"https://mamh.gouv.qc.ca/role/RM80065.xml"},{"c":"80010","n":"Montebello","r":"Outaouais","m":"MRC Papineau","s":838069,"u":"https://mamh.gouv.qc.ca/role/RM80010.xml"},{"c":"80090","n":"Montpellier","r":"Outaouais","m":"MRC Papineau","s":1570776,"u":"https://mamh.gouv.qc.ca/role/RM80090.xml"},{"c":"80085","n":"Mulgrave-et-Derry","r":"Outaouais","m":"MRC Papineau","s":1118417,"u":"https://mamh.gouv.qc.ca/role/RM80085.xml"},{"c":"80110","n":"Namur","r":"Outaouais","m":"MRC Papineau","s":671169,"u":"https://mamh.gouv.qc.ca/role/RM80110.xml"},{"c":"80015","n":"Notre-Dame-de-Bonsecours","r":"Outaouais","m":"MRC Papineau","s":462673,"u":"https://mamh.gouv.qc.ca/role/RM80015.xml"},{"c":"80020","n":"Notre-Dame-de-la-Paix","r":"Outaouais","m":"MRC Papineau","s":789289,"u":"https://mamh.gouv.qc.ca/role/RM80020.xml"},{"c":"80087","n":"Notre-Dame-de-la-Salette","r":"Outaouais","m":"MRC Papineau","s":1008682,"u":"https://mamh.gouv.qc.ca/role/RM80087.xml"},{"c":"80037","n":"Papineauville","r":"Outaouais","m":"MRC Papineau","s":1565634,"u":"https://mamh.gouv.qc.ca/role/RM80037.xml"},{"c":"80045","n":"Plaisance","r":"Outaouais","m":"MRC Papineau","s":854349,"u":"https://mamh.gouv.qc.ca/role/RM80045.xml"},{"c":"80078","n":"Ripon","r":"Outaouais","m":"MRC Papineau","s":1765507,"u":"https://mamh.gouv.qc.ca/role/RM80078.xml"},{"c":"80027","n":"Saint-André-Avellin","r":"Outaouais","m":"MRC Papineau","s":2819483,"u":"https://mamh.gouv.qc.ca/role/RM80027.xml"},{"c":"80125","n":"Saint-Émile-de-Suffolk","r":"Outaouais","m":"MRC Papineau","s":849316,"u":"https://mamh.gouv.qc.ca/role/RM80125.xml"},{"c":"80070","n":"Saint-Sixte","r":"Outaouais","m":"MRC Papineau","s":523259,"u":"https://mamh.gouv.qc.ca/role/RM80070.xml"},{"c":"80050","n":"Thurso","r":"Outaouais","m":"MRC Papineau","s":1462789,"u":"https://mamh.gouv.qc.ca/role/RM80050.xml"},{"c":"80140","n":"Val-des-Bois","r":"Outaouais","m":"MRC Papineau","s":1796330,"u":"https://mamh.gouv.qc.ca/role/RM80140.xml"},{"c":"84050","n":"Alleyn-et-Cawood","r":"Outaouais","m":"MRC Pontiac","s":1373801,"u":"https://mamh.gouv.qc.ca/role/RM84050.xml"},{"c":"84005","n":"Bristol","r":"Outaouais","m":"MRC Pontiac","s":2483424,"u":"https://mamh.gouv.qc.ca/role/RM84005.xml"},{"c":"84025","n":"Bryson","r":"Outaouais","m":"MRC Pontiac","s":488861,"u":"https://mamh.gouv.qc.ca/role/RM84025.xml"},{"c":"84030","n":"Campbell\'s Bay","r":"Outaouais","m":"MRC Pontiac","s":572273,"u":"https://mamh.gouv.qc.ca/role/RM84030.xml"},{"c":"84090","n":"Chichester","r":"Outaouais","m":"MRC Pontiac","s":707848,"u":"https://mamh.gouv.qc.ca/role/RM84090.xml"},{"c":"84015","n":"Clarendon","r":"Outaouais","m":"MRC Pontiac","s":2708872,"u":"https://mamh.gouv.qc.ca/role/RM84015.xml"},{"c":"84060","n":"Fort-Coulonge","r":"Outaouais","m":"MRC Pontiac","s":960950,"u":"https://mamh.gouv.qc.ca/role/RM84060.xml"},{"c":"84035","n":"L\'Île-du-Grand-Calumet","r":"Outaouais","m":"MRC Pontiac","s":1514117,"u":"https://mamh.gouv.qc.ca/role/RM84035.xml"},{"c":"84082","n":"L\'Isle-aux-Allumettes","r":"Outaouais","m":"MRC Pontiac","s":3093182,"u":"https://mamh.gouv.qc.ca/role/RM84082.xml"},{"c":"84040","n":"Litchfield","r":"Outaouais","m":"MRC Pontiac","s":1522251,"u":"https://mamh.gouv.qc.ca/role/RM84040.xml"},{"c":"84065","n":"Mansfield-et-Pontefract","r":"Outaouais","m":"MRC Pontiac","s":3365381,"u":"https://mamh.gouv.qc.ca/role/RM84065.xml"},{"c":"84055","n":"Otter Lake","r":"Outaouais","m":"MRC Pontiac","s":3009158,"u":"https://mamh.gouv.qc.ca/role/RM84055.xml"},{"c":"84020","n":"Portage-du-Fort","r":"Outaouais","m":"MRC Pontiac","s":369796,"u":"https://mamh.gouv.qc.ca/role/RM84020.xml"},{"c":"84100","n":"Rapides-des-Joachims","r":"Outaouais","m":"MRC Pontiac","s":368304,"u":"https://mamh.gouv.qc.ca/role/RM84100.xml"},{"c":"84010","n":"Shawville","r":"Outaouais","m":"MRC Pontiac","s":1195481,"u":"https://mamh.gouv.qc.ca/role/RM84010.xml"},{"c":"84095","n":"Sheenboro","r":"Outaouais","m":"MRC Pontiac","s":862891,"u":"https://mamh.gouv.qc.ca/role/RM84095.xml"},{"c":"84045","n":"Thorne","r":"Outaouais","m":"MRC Pontiac","s":1588053,"u":"https://mamh.gouv.qc.ca/role/RM84045.xml"},{"c":"84070","n":"Waltham","r":"Outaouais","m":"MRC Pontiac","s":1121688,"u":"https://mamh.gouv.qc.ca/role/RM84070.xml"},{"c":"94068","n":"Saguenay","r":"Saguenay--Lac-Saint-Jean","m":"","s":82742187,"u":"https://mamh.gouv.qc.ca/role/RM94068.xml"},{"c":"93042","n":"Alma","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":18767422,"u":"https://mamh.gouv.qc.ca/role/RM93042.xml"},{"c":"93005","n":"Desbiens","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":826071,"u":"https://mamh.gouv.qc.ca/role/RM93005.xml"},{"c":"93022","n":"Hébertville","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":5801577,"u":"https://mamh.gouv.qc.ca/role/RM93022.xml"},{"c":"93065","n":"L\'Ascension-de-Notre-Seigneur","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":2095106,"u":"https://mamh.gouv.qc.ca/role/RM93065.xml"},{"c":"93055","n":"Labrecque","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":1602564,"u":"https://mamh.gouv.qc.ca/role/RM93055.xml"},{"c":"93060","n":"Lamarche","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":1003083,"u":"https://mamh.gouv.qc.ca/role/RM93060.xml"},{"c":"93012","n":"Métabetchouan--Lac-à-la-Croix","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":3768154,"u":"https://mamh.gouv.qc.ca/role/RM93012.xml"},{"c":"93035","n":"Saint-Gédéon","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":2639630,"u":"https://mamh.gouv.qc.ca/role/RM93035.xml"},{"c":"93070","n":"Saint-Henri-de-Taillon","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":1138469,"u":"https://mamh.gouv.qc.ca/role/RM93070.xml"},{"c":"93080","n":"Saint-Ludger-de-Milot","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":987294,"u":"https://mamh.gouv.qc.ca/role/RM93080.xml"},{"c":"93045","n":"Saint-Nazaire","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":1806386,"u":"https://mamh.gouv.qc.ca/role/RM93045.xml"},{"c":"93075","n":"Sainte-Monique","r":"Saguenay--Lac-Saint-Jean","m":"MRC Lac-Saint-Jean-Est","s":1231732,"u":"https://mamh.gouv.qc.ca/role/RM93075.xml"},{"c":"91020","n":"Chambord","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":2664822,"u":"https://mamh.gouv.qc.ca/role/RM91020.xml"},{"c":"91050","n":"La Doré","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":1645575,"u":"https://mamh.gouv.qc.ca/role/RM91050.xml"},{"c":"91005","n":"Lac-Bouchette","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":2688356,"u":"https://mamh.gouv.qc.ca/role/RM91005.xml"},{"c":"91025","n":"Roberval","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":6179180,"u":"https://mamh.gouv.qc.ca/role/RM91025.xml"},{"c":"91010","n":"Saint-André-du-Lac-Saint-Jean","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":840643,"u":"https://mamh.gouv.qc.ca/role/RM91010.xml"},{"c":"91042","n":"Saint-Félicien","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":8439764,"u":"https://mamh.gouv.qc.ca/role/RM91042.xml"},{"c":"91015","n":"Saint-François-de-Sales","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":965675,"u":"https://mamh.gouv.qc.ca/role/RM91015.xml"},{"c":"91035","n":"Saint-Prime","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":2639529,"u":"https://mamh.gouv.qc.ca/role/RM91035.xml"},{"c":"91030","n":"Sainte-Hedwidge","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Domaine-du-Roy","s":1228489,"u":"https://mamh.gouv.qc.ca/role/RM91030.xml"},{"c":"94250","n":"Bégin","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1028823,"u":"https://mamh.gouv.qc.ca/role/RM94250.xml"},{"c":"94220","n":"Ferland-et-Boilleau","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1310407,"u":"https://mamh.gouv.qc.ca/role/RM94220.xml"},{"c":"94210","n":"L\'Anse-Saint-Jean","r":"Saguenay--Lac-Saint-Jean","m":"MRC'
    ' Le Fjord-du-Saguenay","s":2462057,"u":"https://mamh.gouv.qc.ca/role/RM94210.xml"},{"c":"94265","n":"Larouche","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1721302,"u":"https://mamh.gouv.qc.ca/role/RM94265.xml"},{"c":"94205","n":"Petit-Saguenay","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1159002,"u":"https://mamh.gouv.qc.ca/role/RM94205.xml"},{"c":"94215","n":"Rivière-Éternité","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":867134,"u":"https://mamh.gouv.qc.ca/role/RM94215.xml"},{"c":"94255","n":"Saint-Ambroise","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":3896544,"u":"https://mamh.gouv.qc.ca/role/RM94255.xml"},{"c":"94260","n":"Saint-Charles-de-Bourget","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1156135,"u":"https://mamh.gouv.qc.ca/role/RM94260.xml"},{"c":"94245","n":"Saint-David-de-Falardeau","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":4381844,"u":"https://mamh.gouv.qc.ca/role/RM94245.xml"},{"c":"94225","n":"Saint-Félix-d\'Otis","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1955756,"u":"https://mamh.gouv.qc.ca/role/RM94225.xml"},{"c":"94235","n":"Saint-Fulgence","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":2298808,"u":"https://mamh.gouv.qc.ca/role/RM94235.xml"},{"c":"94240","n":"Saint-Honoré","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":4704340,"u":"https://mamh.gouv.qc.ca/role/RM94240.xml"},{"c":"94230","n":"Sainte-Rose-du-Nord","r":"Saguenay--Lac-Saint-Jean","m":"MRC Le Fjord-du-Saguenay","s":1057165,"u":"https://mamh.gouv.qc.ca/role/RM94230.xml"},{"c":"92030","n":"Albanel","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":2159410,"u":"https://mamh.gouv.qc.ca/role/RM92030.xml"},{"c":"92022","n":"Dolbeau-Mistassini","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":9063544,"u":"https://mamh.gouv.qc.ca/role/RM92022.xml"},{"c":"92055","n":"Girardville","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":1352584,"u":"https://mamh.gouv.qc.ca/role/RM92055.xml"},{"c":"92040","n":"Normandin","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":2603492,"u":"https://mamh.gouv.qc.ca/role/RM92040.xml"},{"c":"92060","n":"Notre-Dame-de-Lorette","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":451435,"u":"https://mamh.gouv.qc.ca/role/RM92060.xml"},{"c":"92010","n":"Péribonka","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":1303485,"u":"https://mamh.gouv.qc.ca/role/RM92010.xml"},{"c":"92005","n":"Saint-Augustin","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":529755,"u":"https://mamh.gouv.qc.ca/role/RM92005.xml"},{"c":"92050","n":"Saint-Edmond-les-Plaines","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":526822,"u":"https://mamh.gouv.qc.ca/role/RM92050.xml"},{"c":"92065","n":"Saint-Eugène-d\'Argentenay","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":623505,"u":"https://mamh.gouv.qc.ca/role/RM92065.xml"},{"c":"92070","n":"Saint-Stanislas","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":632403,"u":"https://mamh.gouv.qc.ca/role/RM92070.xml"},{"c":"92045","n":"Saint-Thomas-Didyme","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":1218395,"u":"https://mamh.gouv.qc.ca/role/RM92045.xml"},{"c":"92015","n":"Sainte-Jeanne-d\'Arc","r":"Saguenay--Lac-Saint-Jean","m":"MRC Maria-Chapdelaine","s":1274408,"u":"https://mamh.gouv.qc.ca/role/RM92015.xml"}]}')


def _load_external():
    """同目录或上一级 insurance-intake-extension/ 里的 muni-data.js（有就读，没有返回 None）。"""
    for cand in (os.path.join(_here, 'muni-data.js'),
                 os.path.join(_here, '..', 'insurance-intake-extension', 'muni-data.js')):
        if os.path.exists(cand):
            with open(cand, encoding='utf-8') as f:
                txt = f.read()
            return json.loads(txt[txt.index('{'):txt.rindex('}') + 1])['list']
    return None


_SSL_WARNED = False


def _urlopen(req, timeout=None):
    """urlopen 的证书兜底版：先正常校验；遇到证书校验失败（公司网络的代理证书、
    或个别政府服务器的证书链问题）时，打印一次警告后改用不校验证书重试。
    下载的都是政府公开数据文件；介意的话可改用浏览器手动下载再用 --rqa 指定。"""
    global _SSL_WARNED
    kw = {'timeout': timeout} if timeout else {}
    try:
        return urllib.request.urlopen(req, **kw)
    except Exception as e:
        if 'CERTIFICATE_VERIFY_FAILED' not in str(e) and 'certificate verify failed' not in str(e):
            raise
        if not _SSL_WARNED:
            _SSL_WARNED = True
            print('⚠ 证书校验失败（%s）— 改用不校验证书下载公开数据文件' % str(e)[:80])
        ctx = ssl._create_unverified_context()
        return urllib.request.urlopen(req, context=ctx, **kw)


def _fetch_text(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': 'qc-roll-pack'})
    with _urlopen(req, timeout=timeout) as r:
        return r.read().decode('utf-8', 'replace')


def _strip_code(x):
    return re.sub(r'\s*\(\d+\)\s*$', '', x or '').strip()


def _head_size(m):
    for _ in range(2):
        try:
            req = urllib.request.Request(m['u'], method='HEAD',
                                         headers={'User-Agent': 'qc-roll-pack'})
            with _urlopen(req, timeout=20) as r:
                ln = int(r.headers.get('Content-Length') or 0)
            if ln:
                m['s'] = ln
                return
        except Exception:
            pass
    m['s'] = 0


def _refresh_directory():
    """联网重建目录（gen_muni_data.js 的等价移植）：季度索引 ∪ 年度索引 + 市镇名录补地区/MRC；
    体积与内嵌快照 URL 一致的沿用快照值，其余现测 HEAD。失败返回 None。"""
    try:
        by_code = {}
        txt = _fetch_text('https://mamh.gouv.qc.ca/role/indexRole.csv')
        for line in txt.splitlines()[1:]:
            parts = line.split(',')
            if len(parts) < 3:
                continue
            code, url = parts[0].strip(), parts[2].strip()
            if not re.fullmatch(r'\d{5}', code) or not url.startswith('http'):
                continue
            by_code[code] = {'c': code, 'n': parts[1].strip(), 'u': url, 's': 0, 'r': '', 'm': ''}
        if len(by_code) < 500:
            return None
        ann = None
        for y in (datetime.date.today().year, datetime.date.today().year - 1):
            try:
                ann = _fetch_text('https://donneesouvertes.affmunqc.net/role/indexRole%d.csv' % y)
                break
            except Exception:
                ann = None
        if ann:
            for line in ann.splitlines()[1:]:
                parts = line.split(',')
                if len(parts) < 3:
                    continue
                raw, url = parts[0].strip(), parts[2].strip()
                if not raw.isdigit() or not url.startswith('http'):
                    continue
                code = raw.zfill(5)
                if code in by_code:
                    continue
                by_code[code] = {'c': code, 'n': parts[1].strip(), 'u': url, 's': 0, 'r': '', 'm': ''}
        try:
            mun = _fetch_text('https://donneesouvertes.affmunqc.net/repertoire/MUN.csv')
            rows = list(csv.reader(io.StringIO(mun.lstrip('\ufeff'))))
            hdr = rows[0]
            i_c, i_r, i_m = hdr.index('mcode'), hdr.index('regadm'), hdr.index('mrc')
            reg = {}
            for r in rows[1:]:
                if len(r) > max(i_c, i_r, i_m) and r[i_c]:
                    reg[r[i_c]] = (_strip_code(r[i_r]), _strip_code(r[i_m]))
            for m in by_code.values():
                if m['c'] in reg:
                    m['r'], m['m'] = reg[m['c']]
        except Exception:
            pass  # 地区/MRC 只是展示与排序用，拿不到就留空
        snap = {d['c']: d for d in MUNI_SNAPSHOT['list']}
        need = []
        for m in by_code.values():
            s0 = snap.get(m['c'])
            if s0 and s0['u'] == m['u'] and s0['s']:
                m['s'] = s0['s']
            else:
                need.append(m)
        if need:
            with ThreadPoolExecutor(max_workers=6) as ex:
                list(ex.map(_head_size, need))
        return sorted(by_code.values(), key=lambda m: ((m['r'] or '~~'), (m['m'] or ''), m['n']))
    except Exception:
        return None


def resolve_directory(for_build):
    """构建时先试联网更新（--no-update 跳过），失败/测试模式则外部文件优先、再内嵌快照。
    返回 (目录列表, 是否刚联网刷新)。"""
    if for_build and not NO_UPDATE:
        fresh = _refresh_directory()
        if fresh:
            print('市镇目录已自动更新: %d 个市（%s）' % (len(fresh), datetime.date.today().isoformat()))
            return fresh, True
        print('目录自动更新失败，改用本地目录（外部文件或内嵌快照）')
    ext = _load_external()
    if ext:
        return ext, False
    return MUNI_SNAPSHOT['list'], False


def write_muni_data_js(lst, dest_dir):
    """把目录写成插件用的 muni-data.js（与 gen_muni_data.js 同格式：window.QCMuniData = {...};）。
    覆盖到插件源码目录里，插件/油猴重新加载后就用上新目录。"""
    today = datetime.date.today().isoformat()
    items = [{'c': d['c'], 'n': d['n'], 'r': d['r'], 'm': d['m'], 's': d['s'], 'u': d['u']} for d in lst]
    body = json.dumps({'asOf': today, 'list': items}, ensure_ascii=False, separators=(',', ':'))
    content = ('// 省级名册树数据：地区/MRC/市镇 + 每份 XML 体积（字节）。由 build_index_pack.py 自动更新生成，勿手改。\n'
               '// 来源：MAMH 季度索引 ∪ 年度索引 + Répertoire des municipalités + 逐份 HEAD，生成日期 ' +
               today + '（体积会变）\n'
               'window.QCMuniData = ' + body + ';\n')
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, 'muni-data.js')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(content)
    return path


def run_update_dir():
    """--update-dir：只刷新目录并生成 muni-data.js（给插件更新用），不建包。"""
    global DATA
    DATA, fresh = resolve_directory(True)
    path = write_muni_data_js(DATA, OUT_DIR)
    print('✓ 已生成 %s · %d 个市 · %s' % (path, len(DATA), '联网刷新' if fresh else '本地数据（未刷新）'))


DATA = []  # 入口（main / run_test）里由 resolve_directory 填充

CMM = ('55057 55065 57005 57010 57020 57025 57030 57033 57035 57040 57045 58007 58012 58033 58037 58227 '
       '59010 59015 59020 59025 59030 59035 60005 60013 60020 60028 64008 64015 65005 66007 66023 66032 '
       '66047 66058 66062 66072 66087 66092 66097 66102 66107 66112 66117 66127 66142 67005 67010 67015 '
       '67020 67025 67030 67035 67040 67045 67050 67055 70022 71050 71055 71060 71065 71070 71075 71083 '
       '71090 71095 71100 71105 72005 72010 72015 72020 72025 72032 73005 73010 73015 73020 73025 73030 '
       '73035 74005').split(' ')

# ---------------- mamh.js 的等价移植 ----------------
GENERIC_FR = {
    'RU': 'Rue', 'AV': 'Avenue', 'BO': 'Boulevard', 'CH': 'Chemin', 'PL': 'Place',
    'RTE': 'Route', 'MON': 'Montée', 'RG': 'Rang', 'IMP': 'Impasse', 'CR': 'Croissant',
    'AL': 'Allée', 'PROM': 'Promenade', 'TER': 'Terrasse', 'PARC': 'Parc',
    'CER': 'Cercle', 'COURS': 'Cours', 'DR': 'Drive', 'SQ': 'Square',
}
CARDINAL_FR = {'E': 'Est', 'N': 'Nord', 'S': 'Sud', 'O': 'Ouest',
               'NE': 'Nord-Est', 'NO': 'Nord-Ouest', 'SE': 'Sud-Est', 'SO': 'Sud-Ouest'}
LINK_FR = {'H': "d'", 'J': 'de', 'K': "de l'", 'L': 'de la', 'M': 'des', 'N': 'du'}
LINK_TOKENS = {'DE', 'DU', 'DES', 'LA', 'LE', 'LES', 'AU', 'AUX', 'D', 'L', 'A'}

_TAG_RE = re.compile(r'<(RL\d{4}[A-Z]x?)>([^<]*)</\1>')
_KEY_SPLIT_RE = re.compile(r"[-'’.\s]+")
_TITLE_RE = re.compile(r"(^|[\s\-'])(\S)")
_PARSEINT_RE = re.compile(r'^\s*[+-]?\d+')


def strip_accents(s):
    return ''.join(ch for ch in unicodedata.normalize('NFD', s)
                   if not (0x300 <= ord(ch) <= 0x36F))


def title_case(s):
    return _TITLE_RE.sub(lambda m: m.group(1) + m.group(2).upper(), (s or '').lower())


def index_key(raw_name):
    toks = [tk for tk in _KEY_SPLIT_RE.split(strip_accents((raw_name or '').upper())) if tk]
    return ' '.join(tk for tk in toks if tk not in LINK_TOKENS)


def parse_unit(block):
    """返回一行索引（17 列竖线分隔），与 mamh.js buildIndex 的行格式一致"""
    f = {}
    for code, val in _TAG_RE.findall(block):
        if code not in f:
            f[code] = val.strip()

    def fld(c):
        return f.get(c, '')

    parts = [fld(c) for c in ('RL0104A', 'RL0104B', 'RL0104C', 'RL0104D', 'RL0104E', 'RL0104F')]
    matricule = '-'.join(p for p in parts if p)
    gen = GENERIC_FR.get(fld('RL0101Ex'), '')
    name = title_case(fld('RL0101Gx'))
    link = LINK_FR.get(fld('RL0101Fx'), '')
    card = CARDINAL_FR.get(fld('RL0101Hx'), '')
    street_name = (gen + ' ' if gen else '') + \
                  (link + ('' if link.endswith("'") else ' ') if link else '') + \
                  name + (' ' + card if card else '')
    usage = 'Logement' if fld('RL0105A') == '1000' else ''
    return '|'.join([
        fld('RL0101Ax'), fld('RL0101Bx'), index_key(fld('RL0101Gx')), fld('RL0101Ix'),
        fld('RL0307A'), fld('RL0308A'), fld('RL0306A'), fld('RL0311A'), fld('RL0302A'),
        matricule, fld('RL0402A'), fld('RL0403A'), fld('RL0404A'), fld('RL0405A'),
        usage, street_name,
    ])


def sort_index_text(lines):
    """与 mamh.js sortIndexText 一致：键 = 街键|门牌(parseInt)|市代码，字符串比较"""
    def sort_key(line):
        f = line.split('|')
        m = _PARSEINT_RE.match(f[0]) if f else None
        civic = int(m.group(0)) if m else 0
        return (f[2] if len(f) > 2 else '') + '|' + str(civic) + '|' + (f[16] if len(f) > 16 else '')
    return sorted((l for l in lines if len(l) > 10), key=sort_key)


# ---------------- 逐市流式下载 + 建索引 ----------------
SLICE_CHARS = 33554432  # 32 MB 一片，按 </RLUEx> 边界切（和 JS 版一致，整份 XML 不整串读）


def build_city(item):
    req = urllib.request.Request(item['u'], headers={'User-Agent': 'Mozilla/5.0 (qc-roll-pack)'})
    lines = []
    pending = ''
    decoder = codecs.getincrementaldecoder('utf-8')()

    def build_slice(final):
        nonlocal pending
        if final:
            chunk, pending = pending, ''
        else:
            cut = pending.rfind('</RLUEx>')
            if cut < 0:
                return
            chunk, pending = pending[:cut + 9], pending[cut + 9:]
        pos = 0
        while True:
            s = chunk.find('<RLUEx>', pos)
            if s < 0:
                break
            e = chunk.find('</RLUEx>', s)
            if e < 0:
                break
            lines.append(parse_unit(chunk[s:e + 9]) + '|' + item['c'])
            pos = e + 9

    with _urlopen(req, timeout=180) as res:
        while True:
            data = res.read(1048576)
            if not data:
                break
            pending += decoder.decode(data)
            if len(pending) >= SLICE_CHARS:
                build_slice(False)
    pending += decoder.decode(b'', True)
    build_slice(True)
    return '\n'.join(sort_index_text(lines))


# ---------------- 查询（--test 用：property.js 地址解析 + mamh.js lookupByProvince 的等价移植） ----------------
_POSTAL_RE = re.compile(r'\b[A-Za-z][0-9][A-Za-z]\s?[0-9][A-Za-z][0-9]\b')


def norm_name(s):
    n = strip_accents((s or '').lower()).replace('-', ' ').replace('–', ' ')
    n = re.sub(r'\bst\b', 'saint', n)
    n = re.sub(r'\bste\b', 'sainte', n)
    n = re.sub(r'^(ville de|municipalite de|municipality of|les|le|la)\s+', '', n)
    return re.sub(r'\s+', ' ', n).strip()


CITY_ALIAS_SRC = {
    "Saint-Hubert": "58227", "Greenfield Park": "58227", "LeMoyne": "58227",
    "Le Moyne": "58227", "Verdun": "66023", "LaSalle": "66023",
    "Lachine": "66023", "Saint-Laurent": "66023", "Anjou": "66023",
    "Saint-Léonard": "66023", "Montréal-Nord": "66023", "Pierrefonds": "66023",
    "Roxboro": "66023", "Sainte-Geneviève": "66023", "Pointe-aux-Trembles": "66023",
    "Rivière-des-Prairies": "66023", "Chomedey": "65005", "Sainte-Rose": "65005",
    "Fabreville": "65005", "Vimont": "65005", "Auteuil": "65005",
    "Pont-Viau": "65005", "Duvernay": "65005", "Saint-François": "65005",
    "Sainte-Dorothée": "65005", "Laval-Ouest": "65005", "Laval-des-Rapides": "65005",
    "Saint-Vincent-de-Paul": "65005", "Sainte-Foy": "23027", "Sillery": "23027",
    "Charlesbourg": "23027", "Beauport": "23027", "Loretteville": "23027",
    "Val-Bélair": "23027", "Cap-Rouge": "23027", "Vanier": "23027",
    "Neufchâtel": "23027", "Lac-Saint-Charles": "23027", "Saint-Émile": "23027",
    "Hull": "81017", "Aylmer": "81017", "Buckingham": "81017",
    "Masson-Angers": "81017", "Jonquière": "94068", "Chicoutimi": "94068",
    "La Baie": "94068", "Laterrière": "94068", "Shipshaw": "94068",
    "Charny": "25213", "Saint-Romuald": "25213", "Saint-Jean-Chrysostome": "25213",
    "Saint-Nicolas": "25213", "Saint-Rédempteur": "25213", "Pintendre": "25213",
    "Saint-Étienne-de-Lauzon": "25213", "Bromptonville": "43027", "Deauville": "43027",
    "Fleurimont": "43027", "Lennoxville": "43027", "Rock Forest": "43027",
    "Saint-Élie-d'Orford": "43027", "Ascot": "43027", "Cap-de-la-Madeleine": "37067",
    "Pointe-du-Lac": "37067", "Sainte-Marthe-du-Cap": "37067", "Saint-Louis-de-France": "37067",
    "Trois-Rivières-Ouest": "37067", "La Plaine": "64008", "Lachenaie": "64008",
    "Saint-Luc": "56083", "Iberville": "56083", "Saint-Athanase": "56083",
    "L'Acadie": "56083", "Saint-Antoine": "75017", "Lafontaine": "75017",
    "Bellefeuille": "75017", "Le Gardeur": "60013", "Saint-Bruno": "58037",
}
CITY_ALIAS = {norm_name(k): v for k, v in CITY_ALIAS_SRC.items()}


def resolve_municipality(index, city_hint):
    want = norm_name(city_hint)
    if not want:
        return None
    for e in index:
        if norm_name(e['name']) == want:
            return e
    code = CITY_ALIAS.get(want)
    if code:
        for e in index:
            if e['code'] == code:
                return e
    partial = [e for e in index
               if norm_name(e['name']).startswith(want) or want.startswith(norm_name(e['name']))]
    return partial[0] if len(partial) == 1 else None


def city_from_address(text):
    for seg in (text or '').split(',')[1:]:
        c = _POSTAL_RE.sub('', seg)
        c = re.sub(r'\b(QC|Québec|Quebec|Canada)\b', '', c, flags=re.I)
        c = re.sub(r'\s+', ' ', c).strip()
        if re.fullmatch(r"[A-Za-zÀ-ÿ'’ .-]{2,40}", c):
            return c
    return ''


_SUITE_RE = re.compile(r"\b(?:app|appt|apt|suite|ste|unité|unite|bureau|unit)\.?\s*#?\s*([0-9]+[A-Za-z]?)\b", re.I)
_SUITE_HASH_RE = re.compile(r"#\s*([0-9]+[A-Za-z]?)\b")
_ADDR_RE = re.compile(r"^([0-9]+)\s*(?:-\s*([0-9]+))?\s*([A-Za-zÀ-ÿ])?\s+(.+)$")


def parse_address_input(text):
    full = (text or '').strip()
    if not full:
        return None
    suite = ''
    sm = _SUITE_RE.search(full) or _SUITE_HASH_RE.search(full)
    if sm:
        suite = sm.group(1).upper()
        full = full[:sm.start()] + ' ' + full[sm.end():]
    t = _POSTAL_RE.sub('', full.split(',')[0].strip()).strip()
    if not t:
        return None
    m = _ADDR_RE.match(t)
    if not m:
        return None
    return {'number': int(m.group(1)),
            'rangeEnd': int(m.group(2)) if m.group(2) else None,
            'letter': m.group(3).upper() if m.group(3) else '',
            'street': m.group(4).strip(), 'suite': suite}


_TYPE_RE = re.compile(r"^(av|ave|avenue|r|rue|boul|boulevard|ch|chem|chemin|rte|route|imp|impasse|pl|place|sq|cote|côte|cr|croissant|montee|montée|mtee|mtée|rang|rg|allee|allée|promenade|terrasse|parc|cercle|cours|dr|drive|street|st)\.?\s+", re.I)
_CONN_RE = re.compile(r"^(du|de|des|la|le|les|d['’]|l['’])\s*", re.I)
_DIR_TAIL_RE = re.compile(r"\s+(ouest|est|nord|sud|o|e|n|s)$", re.I)


def street_search_name(street):
    s = (street or '').strip()
    out = _TYPE_RE.sub('', s, count=1)
    if out and out != s:
        prev = None
        while prev != out:
            prev = out
            out = _CONN_RE.sub('', out, count=1)
    out = out or s
    dtoks = out.split()
    if len(dtoks) > 1:
        last = dtoks[-1]
        lk = re.sub(r'\.$', '', strip_accents(last.lower()))
        full = {'o': 'Ouest', 'e': 'Est', 'n': 'Nord', 's': 'Sud'}.get(lk)
        if full and len(re.sub(r'\.$', '', last)) == 1:
            dtoks[-1] = full
            out = ' '.join(dtoks)
    return out


def street_variants(street):
    core = _DIR_TAIL_RE.sub('', street_search_name(street))
    up = core.upper()
    flat = strip_accents(up)
    out = []
    for v in (up, flat):
        for w in (v, v.replace('-', ' '), re.sub(r'\s+', '-', v)):
            if w and w not in out:
                out.append(w)
    return out


def query_keys(parsed):
    keys = []
    for v in street_variants(parsed['street']):
        k = index_key(v)
        if k and k not in keys:
            keys.append(k)
    return keys


def _f16(f):
    return f[16] if len(f) > 16 else ''


def line_matches(f, keys, parsed):
    if f[2] not in keys or f[0] != str(parsed['number']):
        return False
    if parsed['letter'] and f[1] and f[1].upper() != parsed['letter']:
        return False
    if parsed['suite'] and f[3].upper() != str(parsed['suite']).upper():
        return False
    return True


def info_from_line(f):
    return {'civic': f[0], 'letter': f[1], 'muniCode': _f16(f), 'skey': f[2] if len(f) > 2 else '',
            'year': f[4], 'area': f[5], 'floors': f[6], 'units': f[7], 'lot': f[8],
            'matricule': f[9], 'usage': f[14], 'category': '', 'suite': f[3],
            'streetName': f[15], 'valL': f[10], 'valB': f[11], 'valTotal': f[12], 'valPrev': f[13],
            'source': 'mamh'}


def build_street_ranges(text):
    ranges = {}
    pos, cur_key, cur_start, n = 0, None, 0, len(text)
    while pos <= n:
        nl = text.find('\n', pos)
        end = n if nl < 0 else nl
        if end > pos:
            p1 = text.find('|', pos)
            p2 = text.find('|', p1 + 1) if p1 >= 0 else -1
            p3 = text.find('|', p2 + 1) if p2 >= 0 else -1
            key = text[p2 + 1:p3] if (p2 >= 0 and p3 > p2) else ''
            if key != cur_key:
                if cur_key is not None:
                    ranges[cur_key] = (cur_start, pos)
                cur_key, cur_start = key, pos
        if nl < 0:
            break
        pos = nl + 1
    if cur_key is not None:
        ranges[cur_key] = (cur_start, n)
    return ranges


def seg_ranges(seg):
    if seg['ranges'] is None:
        seg['ranges'] = build_street_ranges(seg['text'])
    return seg['ranges']


def prov_exact(segs, parsed, city_code):
    keys = query_keys(parsed)
    out = []
    for seg in segs:
        if len(out) >= 8:
            break
        ranges = seg_ranges(seg)
        for k in keys:
            if len(out) >= 8:
                break
            span = ranges.get(k)
            if not span:
                continue
            for ln in seg['text'][span[0]:span[1]].split('\n'):
                if len(out) >= 8:
                    break
                f = ln.split('|')
                if len(f) < 16 or not line_matches(f, keys, parsed):
                    continue
                if city_code and _f16(f) != city_code:
                    continue
                out.append(info_from_line(f))
    return out


def levenshtein(a, b):
    if a == b:
        return 0
    la, lb = len(a), len(b)
    if abs(la - lb) > 3:
        return 99
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (0 if a[i - 1] == b[j - 1] else 1))
        prev = cur
    return prev[lb]


def prov_fuzzy(segs, parsed, city_code):
    qks = query_keys(parsed)
    qk = qks[0] if qks else None
    if not qk:
        return []
    out = []
    for seg in segs:
        if len(out) >= 5:
            break
        ranges = seg_ranges(seg)
        near = []
        for k in ranges:
            score = -1
            if k == qk:
                score = 0
            elif k.startswith(qk) or qk.startswith(k):
                score = 1
            else:
                d = levenshtein(k, qk)
                if d <= (2 if len(qk) >= 8 else 1):
                    score = 2 + d
            if score >= 0:
                near.append((k, score))
        near.sort(key=lambda x: x[1])
        for nk, _sc in near:
            span = ranges[nk]
            for ln in seg['text'][span[0]:span[1]].split('\n'):
                if len(out) >= 5:
                    break
                f = ln.split('|')
                if len(f) < 16:
                    continue
                if line_matches(f, [nk], parsed) and (not city_code or _f16(f) == city_code):
                    out.append(info_from_line(f))
    if not out and city_code:
        for seg in segs:
            if len(out) >= 5:
                break
            for ln in seg['text'].split('\n'):
                if len(out) >= 5:
                    break
                g = ln.split('|')
                if len(g) < 16:
                    continue
                if _f16(g) == city_code and g[0] == str(parsed['number']) and \
                        (not parsed['suite'] or g[3].upper() == str(parsed['suite']).upper()):
                    out.append(info_from_line(g))
    return out


def _matricule_stem(m):
    s = m or ''
    i = s.rfind('-')
    return s[:i] if i > 0 else s


def count_building_units(segs, info):
    if not info['suite'] or not info['matricule'] or not info['skey']:
        return 0
    stem = _matricule_stem(info['matricule'])
    if not stem or stem == info['matricule']:
        return 0
    n = 0
    for seg in segs:
        span = seg_ranges(seg).get(info['skey'])
        if not span:
            continue
        for ln in seg['text'][span[0]:span[1]].split('\n'):
            f = ln.split('|')
            if len(f) < 17 or f[16] != info['muniCode'] or not f[9]:
                continue
            if _matricule_stem(f[9]) == stem:
                n += 1
    return n


def build_canonical(info, address_text, muni_name):
    s = (info['civic'] or '') + (info['letter'] or '')
    if info['streetName']:
        s = (s + ' ' if s else '') + info['streetName']
    if info['suite']:
        s += ' app. ' + info['suite']
    s += ', ' + muni_name
    m = _POSTAL_RE.search(address_text or '')
    if m:
        s += ' ' + m.group(0).upper()
    return s


def lookup(address_text, prov, directory):
    parsed = parse_address_input(address_text)
    if not parsed:
        return {'ok': False, 'reason': 'addrformat'}
    by_code = {d['code']: d['name'] for d in directory}
    city = city_from_address(address_text)
    muni = resolve_municipality(directory, city) if city else None
    if city and not muni:
        return {'ok': False, 'reason': 'mamhmuni'}
    if not prov['segs']:
        return {'ok': False, 'reason': 'noindex', 'muni': muni['name'] if muni else ''}
    if muni and muni['code'] not in prov['cities']:
        return {'ok': False, 'reason': 'noindex', 'muni': muni['name'], 'muniCode': muni['code']}
    city_code = muni['code'] if muni else None
    alt = None
    if parsed['rangeEnd'] and not parsed['suite']:
        alt = {'number': parsed['rangeEnd'], 'rangeEnd': None, 'letter': parsed['letter'],
               'street': parsed['street'], 'suite': str(parsed['number'])}

    def wrap(info):
        name = by_code.get(info['muniCode']) or (muni['name'] if muni else '')
        bu = count_building_units(prov['segs'], info)
        if bu > 1:
            info['buildingUnits'] = bu
        return {'info': info, 'muni': name, 'muniCode': info['muniCode'],
                'canonical': build_canonical(info, address_text, name)}

    hits = prov_exact(prov['segs'], parsed, city_code)
    if not hits and alt:
        hits = prov_exact(prov['segs'], alt, city_code)
    if len(hits) == 1:
        w = wrap(hits[0])
        return {'ok': True, 'info': w['info'], 'muni': w['muni'],
                'muniCode': w['muniCode'], 'canonical': w['canonical']}
    if len(hits) > 1:
        return {'ok': False, 'reason': 'candidates', 'candidates': [wrap(h) for h in hits]}
    fz = prov_fuzzy(prov['segs'], parsed, city_code)
    if alt:
        fz_alt = prov_fuzzy(prov['segs'], alt, city_code)
        if fz_alt:
            # 单元解释更具体（门牌+单元都对上），排前面；范围解释的候选随后，去重后最多 5 个
            seen, merged = set(), []
            for inf in fz_alt + fz:
                k = inf['matricule'] + '|' + inf['civic'] + '|' + (inf['suite'] or '')
                if k in seen:
                    continue
                seen.add(k)
                if len(merged) < 5:
                    merged.append(inf)
            fz = merged
    if fz:
        return {'ok': False, 'reason': 'candidates', 'candidates': [wrap(h) for h in fz]}
    return {'ok': False, 'reason': 'notfound', 'muni': muni['name'] if muni else ''}


def load_packs():
    # 先找 --out/当前目录，没有再找脚本所在目录；散包（qc-*.pack）和打包文件
    # （qc-packs.zip，--zip 的产出）都认，同名的以散包为准、不重复载入
    import zipfile

    def collect(base):
        items, seen = [], set()
        try:
            fns = sorted(os.listdir(base))
        except Exception:
            return items
        for fn in fns:
            if fn.startswith('qc-') and fn.endswith('.pack') and fn not in seen:
                with open(os.path.join(base, fn), 'rb') as fh:
                    items.append((fn, fh.read()))
                seen.add(fn)
        for fn in fns:
            if fn.startswith('qc-') and fn.endswith('.zip'):
                try:
                    with zipfile.ZipFile(os.path.join(base, fn)) as z:
                        for zn in sorted(z.namelist()):
                            bn = zn.split('/')[-1]
                            if bn.endswith('.pack') and bn not in seen:
                                items.append((bn, z.read(zn)))
                                seen.add(bn)
                except Exception:
                    pass
        return items

    items = collect(OUT_DIR)
    if not items and os.path.abspath(OUT_DIR) != os.path.abspath(_here):
        items = collect(_here)
    segs, cities, postal = [], {}, []
    names = []
    for fn, data in items:
        names.append(fn)
        try:
            i1 = data.index(b'\n')
            i2 = data.index(b'\n', i1 + 1)
            if data[:i1] != b'QCROLLPACK1':
                continue
            manifest = json.loads(data[i1 + 1:i2].decode('utf-8'))
        except Exception:
            continue
        off = i2 + 1
        for mc in manifest['cities']:
            segs.append({'text': data[off:off + mc['bytes']].decode('utf-8'), 'ranges': None})
            cities[mc['c']] = cities.get(mc['c'], 0) + mc['units']
            off += mc['bytes']
        for mc in manifest.get('postal', []):
            postal.append(data[off:off + mc['bytes']].decode('utf-8'))
            off += mc['bytes']
    return {'segs': segs, 'cities': cities, 'postal': postal}, names


def _fmt_info(info):
    lines = []
    bits = []
    if info['year']:
        bits.append('建造年份 ' + info['year'])
    if info['area']:
        bits.append('建筑面积 ' + info['area'] + ' m²')
    if info['floors']:
        bits.append('层数 ' + info['floors'])
    if info['units']:
        bits.append('户数 ' + info['units'])
    if info.get('buildingUnits'):
        bits.append('整栋 ' + str(info['buildingUnits']) + ' 户')
    if bits:
        lines.append('  ' + ' · '.join(bits))
    bits = []
    if info['lot']:
        bits.append('土地面积 ' + info['lot'] + ' m²')
    if info['usage']:
        bits.append('用途 ' + info['usage'])
    if info['matricule']:
        bits.append('Matricule ' + info['matricule'])
    if bits:
        lines.append('  ' + ' · '.join(bits))
    bits = []
    if info['valL']:
        bits.append('土地 $' + info['valL'])
    if info['valB']:
        bits.append('建筑 $' + info['valB'])
    if info['valTotal']:
        bits.append('总计 $' + info['valTotal'])
    if info['valPrev']:
        bits.append('上期 $' + info['valPrev'])
    if bits:
        lines.append('  评估: ' + ' · '.join(bits))
    return lines


def run_test(addr):
    global DATA
    DATA, _fresh = resolve_directory(False)
    prov, names = load_packs()
    if not prov['segs']:
        sys.exit('✗ 没找到可用的索引包（qc-roll-pack*.pack 或 qc-packs.zip）：默认找当前目录（或 --out 指定目录），也没有就找脚本所在目录')
    print('已载入 %d 个包 · %d 个城市的索引' % (len(names), len(prov['cities'])))
    directory = [{'code': d['c'], 'name': d['n']} for d in DATA]
    res = lookup(addr, prov, directory)
    if res['ok']:
        print('✓ 命中: ' + res['canonical'])
        for ln in _fmt_info(res['info']):
            print(ln)
    elif res['reason'] == 'candidates':
        print('找到 %d 个候选（地址写法和名册不完全一致，确认是哪一个）:' % len(res['candidates']))
        for c in res['candidates']:
            print('  - ' + c['canonical'] + ' · 总值 $' + (c['info']['valTotal'] or '—'))
    elif res['reason'] == 'noindex':
        print('✗ 该城市还没有索引（不在已载入的包里）' + ('：' + res.get('muni', '') if res.get('muni') else ''))
    elif res['reason'] == 'mamhmuni':
        print('✗ 地址里的城市名认不出来，换官方城市名试试')
    elif res['reason'] == 'addrformat':
        print('✗ 地址格式解析失败（要以门牌号开头，如 "766 av Johnson, Mont-Royal"）')
    else:
        print('✗ 没找到这个地址（索引里查无此门牌/街道）')


# ---------------- 邮编段（RQA 官方地址库 → 按邮编排序的地址行） ----------------
RQA_URL = 'https://diffusion.mern.gouv.qc.ca/diffusion/RGQ/Vectoriel/Theme/Local/RQA/CSV/RQA_CSV.zip'


def _download_rqa(cache):
    """下载 RQA zip 到 cache：断点续传（复用同目录 RQA_CSV.zip.tmp 的已有部分）、
    单次读超时 120 秒（连接卡死会报错退出而不是无限等）、进度带总量显示。"""
    tmp = cache + '.tmp'
    have = os.path.getsize(tmp) if os.path.exists(tmp) else 0
    total = 0
    try:
        hreq = urllib.request.Request(RQA_URL, method='HEAD', headers={'User-Agent': 'qc-roll-pack'})
        with _urlopen(hreq, timeout=30) as r:
            total = int(r.headers.get('Content-Length') or 0)
    except Exception:
        pass
    if have and total and have >= total:
        os.replace(tmp, cache)
        return
    headers = {'User-Agent': 'qc-roll-pack'}
    if have:
        headers['Range'] = 'bytes=%d-' % have
        print('  断点续传: 已有 %d MB%s' % (have >> 20, (' / %d MB' % (total >> 20)) if total else ''))
    try:
        with _urlopen(urllib.request.Request(RQA_URL, headers=headers), timeout=120) as r:
            resume = bool(have) and getattr(r, 'status', 200) == 206
            if not resume:
                have = 0
            if not total:
                total = have + int(r.headers.get('Content-Length') or 0)
            done = last = have
            with open(tmp, 'ab' if resume else 'wb') as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
                    done += len(chunk)
                    if done - last >= (25 << 20):
                        last = done
                        print('  …%d%s MB' % (done >> 20, (' / %d' % (total >> 20)) if total else ''))
    except Exception as e:
        kept = os.path.getsize(tmp) if os.path.exists(tmp) else 0
        print('  下载中断（已存 %d MB）: %s — 重新运行同一命令会断点续传' % (kept >> 20, e))
        raise
    if total and done < total:
        # 连接被中途掐断时 read() 可能直接返回空而不抛错；不完整的下载留在 .tmp，
        # 下次运行会续传，绝不能当成完整文件改名成正式缓存（否则解压必然失败）
        raise IOError('下载不完整: %d / %d 字节 — 重新运行同一命令会断点续传' % (done, total))
    os.replace(tmp, cache)


def _rqa_open():
    """返回可供 csv 读取的文本流：优先 --rqa 指定，其次输出目录缓存，最后下载（822 MB）。"""
    import zipfile
    path = RQA_PATH
    if not path:
        cache = os.path.join(OUT_DIR, 'RQA_CSV.zip')
        if os.path.exists(cache) and not RQA_REFRESH:
            print('邮编数据: 复用缓存 %s（%s）' % (cache, time.strftime('%Y-%m-%d', time.gmtime(os.path.getmtime(cache)))))
            path = cache
        else:
            print('邮编数据: 下载 RQA（822 MB，每月更新）…')
            _download_rqa(cache)
            path = cache
    if path.lower().endswith('.zip'):
        zf = zipfile.ZipFile(path)
        name = [n for n in zf.namelist() if n.lower().endswith('.csv')][0]
        return io.TextIOWrapper(zf.open(name), encoding='utf-8-sig', newline='')
    return open(path, encoding='utf-8-sig', newline='')


def build_postal_text(scope_codes):
    """从 RQA 生成邮编段文本：邮编⇥门牌⇥街道⇥单元⇥城市代码，按邮编/街道/门牌/单元
    排序；去掉已销毁地址（etat=Détruite）、无邮编/无门牌行与完全重复行。"""
    seen = set()
    rows = []
    with _rqa_open() as fh:
        rd = csv.reader(fh)
        hdr = next(rd)
        ix = {n: hdr.index(n) for n in ('etat', 'code_municipalite', 'code_postal',
                                        'numero_municipal', 'numero_municipal_suffixe',
                                        'odonyme_recompose_normal', 'numero_unite')}
        n = 0
        for r in rd:
            n += 1
            if n % 1000000 == 0:
                print('  已扫描 %d 万行…' % (n // 10000))
            if r[ix['etat']] == 'Détruite' or r[ix['code_municipalite']] not in scope_codes:
                continue
            pc = (r[ix['code_postal']] or '').replace(' ', '').upper()
            civic = (r[ix['numero_municipal']] or '').strip()
            if not pc or not civic:
                continue
            civic += (r[ix['numero_municipal_suffixe']] or '').strip()
            street = r[ix['odonyme_recompose_normal']]
            unit = (r[ix['numero_unite']] or '').strip()
            line = '\t'.join([pc, civic, street, unit, r[ix['code_municipalite']]])
            if line in seen:
                continue
            seen.add(line)
            cm = re.match(r'\d+', civic)
            ukey = (0, int(unit), '') if unit.isdigit() else (1, 0, unit)
            rows.append(((pc, street, int(cm.group()) if cm else 0, civic, ukey), line))
    print('  排序中（%d 个地址）…' % len(rows))
    rows.sort(key=lambda t: t[0])
    return '\n'.join(t[1] for t in rows), len(rows)


def write_postal_packs(text, scope_label, as_of):
    """邮编段单独成文件 qc-postal-pack-partN.pack（清单 cities 为空、条目在 postal 下，
    旧版导入器读到空 cities 会直接跳过，不受影响）。"""
    chunks = split_city(text)
    part_no = 0
    paths = []
    cur_entries, cur_bufs, cur_bytes = [], [], 0

    def flush():
        nonlocal part_no, cur_entries, cur_bufs, cur_bytes
        if not cur_entries:
            return
        part_no += 1
        manifest = {'v': 1, 'kind': 'postal', 'asOf': as_of,
                    'scope': '%s-postal-part%d' % (scope_label, part_no),
                    'cities': [], 'postal': cur_entries}
        header = ('QCROLLPACK1\n' + json.dumps(manifest, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        out = os.path.join(OUT_DIR, 'qc-postal-pack-part%d.pack' % part_no)
        with open(out, 'wb') as fh:
            fh.write(header)
            for b in cur_bufs:
                fh.write(b)
        print('✓ 邮编 part%d: %d 块 · %.1f MB → %s' % (part_no, len(cur_entries), os.path.getsize(out) / 1048576, out))
        paths.append(out)
        cur_entries, cur_bufs, cur_bytes = [], [], 0

    for ci, (cbuf, cunits) in enumerate(chunks):
        if cur_entries and cur_bytes + len(cbuf) > LIMIT_BYTES:
            flush()
        e = {'k': 'postal', 'units': cunits, 'bytes': len(cbuf)}
        if len(chunks) > 1:
            e['p'] = ci
            if ci == 0:
                e['f'] = 1
        cur_entries.append(e)
        cur_bufs.append(cbuf)
        cur_bytes += len(cbuf)
    flush()
    return part_no, paths


def run_test_pc(pc_in):
    global DATA
    DATA, _fresh = resolve_directory(False)
    prov, _names = load_packs()
    if not prov['postal']:
        sys.exit('✗ 没找到邮编包（qc-postal-pack*.pack 或 qc-packs.zip）：先建一次包（默认会带邮编段）')
    pc = re.sub(r'\s+', '', pc_in).upper()
    name_by_code = {d['c']: d['n'] for d in DATA}
    hits = []
    for text in prov['postal']:
        for ln in text.split('\n'):
            if ln.startswith(pc + '\t'):
                hits.append(ln.split('\t'))
    if not hits:
        print('✗ 邮编 %s 在已载入的邮编包里没有地址' % pc_in)
        return
    print('邮编 %s · 共 %d 个地址:' % ((pc[:3] + ' ' + pc[3:]) if len(pc) == 6 else pc, len(hits)))
    for f in hits[:500]:
        print('  - ' + f[1] + ' ' + f[2] + ((' app. ' + f[3]) if f[3] else '') +
              ', ' + name_by_code.get(f[4], f[4]))
    if len(hits) > 500:
        print('  …（只显示前 500 个）')


# ---------------- 城市文本按行边界切块（每块 ≤LIMIT_BYTES） ----------------
def split_city(text):
    buf = text.encode('utf-8')
    if len(buf) <= LIMIT_BYTES:
        return [(buf, len(text.split('\n')) if text else 0)]
    groups, cur, cur_bytes = [], [], 0
    for ln in text.split('\n'):
        lb = len(ln.encode('utf-8')) + 1  # +1 预留连接符 \n（偏保守，保证块不超限）
        if cur and cur_bytes + lb > LIMIT_BYTES:
            groups.append(cur)
            cur, cur_bytes = [], 0
        cur.append(ln)
        cur_bytes += lb
    if cur:
        groups.append(cur)
    out = []
    for ls in groups:
        t = '\n'.join(ls)
        out.append((t.encode('utf-8'), len(ls)))
    return out


# ---------------- 主流程：建一市、切块、攒一包，满了就落盘 ----------------
def main():
    global DATA
    DATA, fresh = resolve_directory(True)
    os.makedirs(OUT_DIR, exist_ok=True)
    if fresh:
        # 联网刷新成功 → 顺带把新目录写成 muni-data.js，可直接拿去更新插件
        print('已生成插件目录文件: ' + write_muni_data_js(DATA, OUT_DIR))
    by_code = {d['c']: d for d in DATA}
    if CODES:
        lst = [by_code[c] for c in CODES if c in by_code]
    elif ALL:
        lst = list(DATA)
    else:
        lst = [by_code[c] for c in CMM if c in by_code]
    lst.sort(key=lambda d: -d['s'])
    if LIMIT > 0:
        lst = lst[:LIMIT]
    as_of = time.strftime('%Y-%m-%d', time.gmtime())
    scope = 'prov' if ALL else 'cmm'
    print('范围 %s · 城市数 %d · 每包 ≤%s MB · 输出目录 %s' % ('全省' if ALL else '大蒙特利尔', len(lst), CHUNK_MB, OUT_DIR))

    part_no = 0
    written = []
    cur_cities, cur_bufs, cur_bytes, total_units = [], [], 0, 0

    def flush_part():
        nonlocal part_no, cur_cities, cur_bufs, cur_bytes
        if not cur_cities:
            return
        part_no += 1
        manifest = {'v': 1, 'asOf': as_of, 'scope': '%s-part%d' % (scope, part_no), 'cities': cur_cities}
        header = ('QCROLLPACK1\n' + json.dumps(manifest, ensure_ascii=False, separators=(',', ':')) + '\n').encode('utf-8')
        out = os.path.join(OUT_DIR, 'qc-roll-pack-part%d.pack' % part_no)
        with open(out, 'wb') as fh:
            fh.write(header)
            for b in cur_bufs:
                fh.write(b)
        print('✓ part%d: %d 条目 · %.1f MB → %s' % (part_no, len(cur_cities), os.path.getsize(out) / 1048576, out))
        written.append(out)
        cur_cities, cur_bufs, cur_bytes = [], [], 0

    failed = []
    todo = [] if POSTAL_ONLY else lst
    for pass_no in (1, 2):
        if pass_no == 2:
            if not failed:
                break
            print('第一轮 %d 个城市失败，30 秒后统一重试一次…' % len(failed))
            time.sleep(30)
            todo, failed = failed, []
        for item in todo:
            t0 = time.time()
            try:
                text = build_city(item)
                buf = text.encode('utf-8')
                units = len(text.split('\n')) if text else 0
                total_units += units
                print('%s (%s) %d 户 · %.1f MB · %ds' % (item['n'], item['c'], units, len(buf) / 1048576, time.time() - t0))
                chunks = split_city(text)
                for ci, (cbuf, cunits) in enumerate(chunks):
                    if cur_cities and cur_bytes + len(cbuf) > LIMIT_BYTES:
                        flush_part()
                    entry = {'c': item['c'], 'n': item['n'], 'units': cunits, 'bytes': len(cbuf)}
                    if len(chunks) > 1:
                        entry['p'] = ci
                        if ci == 0:
                            entry['f'] = 1
                    cur_cities.append(entry)
                    cur_bufs.append(cbuf)
                    cur_bytes += len(cbuf)
            except Exception as e:  # 单市失败先记下，第一轮结束后统一重试一次
                failed.append(item)
                print('%s (%s) 失败: %s%s' % (item['n'], item['c'], e, '（待重试）' if pass_no == 1 else '（跳过）'))
            if PAUSE_MS:
                time.sleep(PAUSE_MS / 1000.0)
    if failed:
        print('⚠ 仍有 %d 个城市失败、不在包里: %s' % (len(failed), '、'.join('%s (%s)' % (x['n'], x['c']) for x in failed)))
    flush_part()
    if not NO_POSTAL:
        try:
            ptext, naddr = build_postal_text({d['c'] for d in lst})
            if ptext:
                nparts, ppaths = write_postal_packs(ptext, scope, as_of)
                written.extend(ppaths)
                print('✓ 邮编段: %d 个地址 · %d 个邮编包' % (naddr, nparts))
        except Exception as e:
            print('邮编段失败（名册包不受影响）: %s' % e)
    if ZIP:
        if written:
            import zipfile
            zpath = os.path.join(OUT_DIR, 'qc-packs.zip')
            raw = sum(os.path.getsize(p) for p in written)
            with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                for p in written:
                    z.write(p, os.path.basename(p))
            for p in written:
                os.remove(p)
            print('✓ 已打包: %d 个包文件 → %s（%.1f MB → %.1f MB，散文件已删除；插件和 --test 都可直接读这个 zip）'
                  % (len(written), zpath, raw / 1048576, os.path.getsize(zpath) / 1048576))
        else:
            print('（--zip: 本次没有生成包文件，跳过打包）')
    if POSTAL_ONLY:
        print('✓ 全部完成（仅邮编段）· 范围 %d 市' % len(lst))
    else:
        print('✓ 全部完成: %d 个包 · %d 市 · %d 户' % (part_no, len(lst), total_units))


if __name__ == '__main__':
    if UPDATE_DIR:
        run_update_dir()
    elif TEST_PC:
        run_test_pc(TEST_PC)
    elif TEST_ADDR:
        run_test(TEST_ADDR)
    else:
        main()
