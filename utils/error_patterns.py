"""
C 语言错误模式库 + 推荐练习题库
================================
为「处方」功能提供"血肉"：当某知识点被诊断薄弱时，
给出该知识点最常见的错误模式（具体错因）与对应的练习题（行动）。

结构说明：
- 每个知识点映射到一组「错误模式 errors」+「推荐练习 practices」
- errors：学生在这个知识点上最常见的具体错误（"忘加 &"、"野指针"…）
- practices：针对该错误模式的练习题（题名 + 难度 + 一句说明）

注意：这是「预置的常见错误模式」知识库，并非从学生真实答题记录中
动态挖掘（现有数据仅 student/question/kp_ids/correct，无错因标注）。
后续若接入带错因标注的题库，可替换为动态归因。

对外接口：
- get_error_patterns(kp_id) -> {"errors": [...], "practices": [...]}
  查不到时返回通用兜底。
"""

import os
import sys
from typing import Dict, List

# 与其它 utils 模块保持一致：直接以脚本方式运行时可 import 项目根下的包
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# ==================== 错误模式与题目库 ====================
# 每个知识点：errors = [{"name", "desc"}]，practices = [{"title", "difficulty", "desc"}]
ERROR_PATTERNS: Dict[int, dict] = {
    # ---------- 第一章：C语言基础入门 ----------
    # 说明（2026-09-19 补齐）：第 1~4 章原先没有预置，处方里只能显示兜底的
    #「基础概念不清」，是一句读完等于没读的空话。这里按同样口径补齐为具体错法。
    1: {  # C语言概述与开发环境
        "errors": [
            {"name": "把源码当程序跑", "desc": "双击 .c 文件发现打不开，没意识到必须先编译成 .exe"},
            {"name": "把编译错误当运行结果", "desc": "编译没过，程序根本没生成，却盯着屏幕找输出"},
        ],
        "practices": [
            {"title": "走通编译运行三步", "difficulty": "入门", "desc": "源码 → 编译 → 运行，缺一步都没结果"},
        ],
    },
    2: {  # 程序结构与基本语法
        "errors": [
            {"name": "main 拼写错", "desc": "写成 Main 或 mian，链接时找不到程序入口"},
            {"name": "漏写 return 0", "desc": "main 声明成 int 却没有返回值"},
            {"name": "漏分号或大括号不成对", "desc": "语句末尾漏分号，或 { 与 } 数量不匹配"},
        ],
        "practices": [
            {"title": "默写 main 骨架", "difficulty": "入门", "desc": "int main(void) { return 0; }"},
        ],
    },
    3: {  # 标识符与关键字
        "errors": [
            {"name": "数字开头命名", "desc": "变量名写成 2nd、1count，编译直接报错"},
            {"name": "用关键字当变量名", "desc": "把 int、for、class 这类保留词拿来当命名"},
        ],
        "practices": [
            {"title": "判断合法标识符", "difficulty": "入门", "desc": "字母/数字/下划线，且不能数字打头"},
        ],
    },
    4: {  # 数据类型概述
        "errors": [
            {"name": "用 int 存小数", "desc": "小数点后被静默截断，程序不报错但结果错了"},
            {"name": "类型挑得过小", "desc": "该用 double 却用 float，精度不够又不报错"},
        ],
        "practices": [
            {"title": "为数据挑类型", "difficulty": "入门", "desc": "整数 int、小数 double、单字符 char"},
        ],
    },
    5: {  # 常量与变量声明
        "errors": [
            {"name": "先使用后声明", "desc": "在声明之前就用了变量，编译器还不认识这个名字"},
            {"name": "声明混在语句中间", "desc": "老标准要求声明写在代码块的开头"},
        ],
        "practices": [
            {"title": "变量声明与初始化", "difficulty": "入门", "desc": "先声明、再赋值、后使用"},
        ],
    },
    # ---------- 第二章：基本数据类型 ----------
    6: {  # 整型(int/short/long)
        "errors": [
            {"name": "溢出翻成负数", "desc": "int 装 21 亿以上的数直接翻符号，还不报错"},
            {"name": "长度修饰符写错", "desc": "long long 用 %d 打印，输出被截断"},
        ],
        "practices": [
            {"title": "大数用 long long", "difficulty": "进阶", "desc": "体会 int 溢出的边界在哪"},
        ],
    },
    7: {  # 浮点型(float/double)
        "errors": [
            {"name": "用 == 比较小数", "desc": "0.1+0.2 不等于 0.3，条件永远不成立"},
            {"name": "%f 与 %lf 混用", "desc": "scanf 里读 double 必须写 %lf，写 %f 会读出乱值"},
        ],
        "practices": [
            {"title": "浮点数判等", "difficulty": "进阶", "desc": "差值的绝对值小于 eps 才算相等"},
        ],
    },
    8: {  # 字符型(char)
        "errors": [
            {"name": "把 '0' 当成 0", "desc": "'0' 的 ASCII 码是 48，不是数值 0"},
            {"name": "字符与整数混算", "desc": "'A'+1 得到 'B'，写成 A+1 则编译不过"},
        ],
        "practices": [
            {"title": "字符与数字互转", "difficulty": "入门", "desc": "用 c - '0' 把数字字符转成数字"},
        ],
    },
    9: {  # 类型转换(隐式/显式)
        "errors": [
            {"name": "整数相除丢小数", "desc": "5/2 就已经得 2，再赋给 double 也救不回来"},
            {"name": "该强制转换却没写", "desc": "大类型转小类型被截断，不加 (int) 也能过编译"},
        ],
        "practices": [
            {"title": "整数除法求平均值", "difficulty": "入门", "desc": "除号两边至少一个写成小数"},
        ],
    },
    10: {  # 变量的存储类型
        "errors": [
            {"name": "以为 static 每次重置", "desc": "static 局部变量只初始化一次，之后一直记得上次的值"},
            {"name": "局部遮蔽全局", "desc": "函数里多写一个类型名，就定义了一个新变量而不是改全局"},
        ],
        "practices": [
            {"title": "static 计数调用次数", "difficulty": "进阶", "desc": "观察返回 1、2、3 的递增"},
        ],
    },
    11: {  # sizeof操作符
        "errors": [
            {"name": "在函数里求数组长度", "desc": "数组传进函数后退化成指针，sizeof 量到的是指针大小"},
            {"name": "以为 sizeof 会求值", "desc": "sizeof(i++) 只算类型大小，i++ 根本不会执行"},
        ],
        "practices": [
            {"title": "求数组元素个数", "difficulty": "入门", "desc": "sizeof(a) / sizeof(a[0])"},
        ],
    },
    # ---------- 第三章：运算符与表达式 ----------
    12: {  # 算术运算符
        "errors": [
            {"name": "整数相除丢小数", "desc": "7/2 得 3 而不是 3.5"},
            {"name": "对小数用 %", "desc": "% 只对整数有效，对 double 用直接编译报错"},
            {"name": "自增自减读错顺序", "desc": "i++ + ++i 这类写法，前后缀顺序不同结果就不同"},
        ],
        "practices": [
            {"title": "求商与余数", "difficulty": "入门", "desc": "7/2 = 3，7%2 = 1"},
            {"title": "前缀与后缀自增", "difficulty": "进阶", "desc": "++i 与 i++ 在表达式里的差别"},
        ],
    },
    13: {  # 赋值运算符
        "errors": [
            {"name": "把 == 写成 =", "desc": "条件里写成了赋值，恒为真而且还改了变量值"},
            {"name": "复合赋值理解错", "desc": "a += b 等价于 a = a + b，与 a =+ b 完全是两回事"},
        ],
        "practices": [
            {"title": "复合赋值等价改写", "difficulty": "入门", "desc": "a += 3 展开成 a = a + 3"},
        ],
    },
    14: {  # 关系运算符
        "errors": [
            {"name": "连写区间判断", "desc": "0<a<10 实际是 (0<a)<10，等于判 0 或 1 是否小于 10，恒为真"},
            {"name": "浮点数用 == 比较", "desc": "两个小数几乎不可能精确相等"},
        ],
        "practices": [
            {"title": "判断数值是否在区间内", "difficulty": "入门", "desc": "必须拆成 0 < a && a < 10"},
        ],
    },
    15: {  # 逻辑运算符
        "errors": [
            {"name": "把 & 当 && 用", "desc": "少了短路保护，指针为空时后半段照算，程序直接崩"},
            {"name": "依赖短路副作用", "desc": "把带副作用的表达式塞进 && 右半边，左边为假时它不执行"},
        ],
        "practices": [
            {"title": "判空之后再取值", "difficulty": "进阶", "desc": "p != NULL && p->x > 0"},
        ],
    },
    16: {  # 位运算符
        "errors": [
            {"name": "位运算优先级算错", "desc": "flag & MASK == 1 实际是 flag & (MASK==1)，必须加括号"},
            {"name": "按位与逻辑混用", "desc": "& | 是全都要算，&& || 有短路，两者不是一回事"},
        ],
        "practices": [
            {"title": "分清 & 与 &&", "difficulty": "入门", "desc": "按位与和逻辑与的写法完全不同"},
            {"title": "求按位与的值", "difficulty": "进阶", "desc": "6 & 3 = 2，注意与 && 的区分"},
        ],
    },
    17: {  # 条件与逗号运算符
        "errors": [
            {"name": "三目两边类型不一致", "desc": "一边 int 一边 double，结果被隐式转换"},
            {"name": "逗号表达式取错值", "desc": "printf(\"%d\", (1,2,3)) 只输出最后一个 3"},
        ],
        "practices": [
            {"title": "三目运算符取较大值", "difficulty": "入门", "desc": "(a > b) ? a : b"},
        ],
    },
    18: {  # 运算符优先级与结合性
        "errors": [
            {"name": "指针与自增组合误读", "desc": "*p++ 是先取 *p 再挪指针，(*p)++ 是把指向的值加一"},
            {"name": "移位与加法混写", "desc": "a << 1 + 2 实际是 a << (1+2)，不是 (a<<1)+2"},
        ],
        "practices": [
            {"title": "给表达式加括号", "difficulty": "进阶", "desc": "拿不准优先级就先加括号"},
        ],
    },
    # ---------- 第四章：输入输出 ----------
    19: {  # printf格式化输出
        "errors": [
            {"name": "格式符与类型不匹配", "desc": "用 %d 打印 double，屏幕上是乱码或 0"},
            {"name": "格式符个数与参数不符", "desc": "三个 %d 只给了两个参数，多出来的位置输出随机值"},
        ],
        "practices": [
            {"title": "格式化输出整数与小数", "difficulty": "入门", "desc": "%d 对整数、%f 对小数"},
        ],
    },
    20: {  # scanf格式化输入
        "errors": [
            {"name": "漏写取地址符 &", "desc": "scanf(\"%d\", n) 少了一个 &，程序可能当场崩"},
            {"name": "读 double 用了 %d", "desc": "scanf 里读 double 必须写 %lf"},
        ],
        "practices": [
            {"title": "读两个整数并求和", "difficulty": "入门", "desc": "每个普通变量前都要加 &"},
        ],
    },
    21: {  # 字符输入输出
        "errors": [
            {"name": "残留换行被读走", "desc": "scanf 之后的换行还留在缓冲区，被 getchar 当成一个字符"},
            {"name": "把 getchar 返回值存 char", "desc": "它返回 int 才能表示 EOF，存成 char 会误判文件结束"},
        ],
        "practices": [
            {"title": "读字符前先清换行", "difficulty": "入门", "desc": "数字输入后补一句 getchar()"},
        ],
    },
    22: {  # 字符串输入输出
        "errors": [
            {"name": "%s 读长串越界", "desc": "scanf(\"%s\") 不限长度，输入超长直接踩坏内存"},
            {"name": "以为 %s 能读空格", "desc": "%s 遇到空格就停，整行输入要用 fgets"},
        ],
        "practices": [
            {"title": "整行读入字符串", "difficulty": "入门", "desc": "fgets(s, sizeof(s), stdin)"},
        ],
    },
    # ---------- 第五章：控制结构 ----------
    23: {  # if-else条件分支
        "errors": [
            {"name": "把 = 当成 ==", "desc": "条件判断里写成了赋值，比如 if(a=1) 永远为真"},
            {"name": "else 悬空", "desc": "多层 if 嵌套时 else 匹配到了错误的 if"},
        ],
        "practices": [
            {"title": "if-else 判断奇偶", "difficulty": "入门", "desc": "练习 == 与 = 的区分"},
            {"title": "嵌套 if 的 else 配对", "difficulty": "进阶", "desc": "找 else 到底属于哪个 if"},
        ],
    },
    24: {  # switch-case多分支
        "errors": [
            {"name": "漏写 break", "desc": "case 穿透，一个分支执行完继续往下掉"},
            {"name": "case 后用变量", "desc": "case 后必须是常量，不能是变量"},
        ],
        "practices": [
            {"title": "switch 实现简单计算器", "difficulty": "入门", "desc": "注意每个 case 后补 break"},
        ],
    },
    25: {  # while循环
        "errors": [
            {"name": "循环条件永真", "desc": "忘了更新循环变量，导致死循环"},
            {"name": "循环变量没初始化", "desc": "进入循环前循环变量是垃圾值"},
        ],
        "practices": [
            {"title": "while 累加 1~100", "difficulty": "入门", "desc": "观察循环变量何时更新"},
        ],
    },
    26: {  # do-while循环
        "errors": [
            {"name": "忘了 do-while 至少执行一次", "desc": "先执行后判断，和 while 搞混"},
        ],
        "practices": [
            {"title": "do-while 输入校验", "difficulty": "入门", "desc": "至少执行一次的场景"},
        ],
    },
    27: {  # for循环
        "errors": [
            {"name": "循环边界越界", "desc": "i<=n 写成了本应 i<n，多跑一次越界"},
            {"name": "分号写成逗号", "desc": "for 的三个表达式之间用分号，误用逗号"},
        ],
        "practices": [
            {"title": "for 遍历数组求和", "difficulty": "入门", "desc": "注意下标从 0 到 n-1"},
            {"title": "for 步长与边界", "difficulty": "进阶", "desc": "间隔遍历的边界判断"},
        ],
    },
    28: {  # break与continue
        "errors": [
            {"name": "continue 用错位置", "desc": "continue 跳到条件判断而非循环体结尾，导致死循环"},
            {"name": "多层循环漏 break", "desc": "break 只跳出最近一层循环"},
        ],
        "practices": [
            {"title": "找素数（break 用法）", "difficulty": "进阶", "desc": "用 break 提前结束内层判断"},
        ],
    },
    29: {  # 嵌套循环与goto
        "errors": [
            {"name": "内层循环变量未重置", "desc": "进入内层循环前忘了把计数器归零"},
            {"name": "内外层变量同名", "desc": "内外层用同一个变量 i，互相干扰"},
        ],
        "practices": [
            {"title": "打印乘法口诀表", "difficulty": "进阶", "desc": "双层 for，注意内外层变量"},
            {"title": "打印三角形图案", "difficulty": "进阶", "desc": "内层循环次数随外层变化"},
        ],
    },

    # ---------- 第六章：函数 ----------
    30: {  # 函数定义与声明
        "errors": [
            {"name": "先调用后定义未声明", "desc": "main 里用了函数但前面没声明也没定义"},
        ],
        "practices": [
            {"title": "函数声明前置", "difficulty": "入门", "desc": "理解声明与定义的区别"},
        ],
    },
    31: {  # 函数参数与返回值
        "errors": [
            {"name": "形参实参类型不匹配", "desc": "传 int 给 double 形参，或反之"},
            {"name": "返回类型写错", "desc": "函数有返回值却声明成 void"},
        ],
        "practices": [
            {"title": "求两数最大值的函数", "difficulty": "入门", "desc": "注意返回类型与 return"},
        ],
    },
    32: {  # 函数调用与嵌套
        "errors": [
            {"name": "函数调用忘了括号", "desc": "把函数名当变量用，漏了 ()"},
        ],
        "practices": [
            {"title": "函数嵌套调用求组合", "difficulty": "进阶", "desc": "一个函数里调另一个"},
        ],
    },
    33: {  # 递归函数
        "errors": [
            {"name": "缺终止条件", "desc": "递归没有 base case，栈溢出"},
            {"name": "终止条件写错", "desc": "base case 永远达不到"},
        ],
        "practices": [
            {"title": "递归求阶乘", "difficulty": "进阶", "desc": "先写终止条件 n==0"},
            {"title": "递归求斐波那契", "difficulty": "挑战", "desc": "理解两次递归调用"},
        ],
    },
    34: {  # 局部变量与全局变量
        "errors": [
            {"name": "局部变量遮蔽全局", "desc": "函数内定义了同名局部变量，误以为改了全局"},
        ],
        "practices": [
            {"title": "局部 vs 全局作用域", "difficulty": "进阶", "desc": "观察同名变量的值变化"},
        ],
    },
    35: {  # 内部函数与外部函数
        "errors": [
            {"name": "static 与 extern 混淆", "desc": "多文件里函数可见性搞错"},
        ],
        "practices": [
            {"title": "多文件函数链接", "difficulty": "挑战", "desc": "static 限定函数作用域"},
        ],
    },

    # ---------- 第七章：数组 ----------
    36: {  # 一维数组
        "errors": [
            {"name": "数组越界", "desc": "下标写到 n，超出 0~n-1 范围"},
            {"name": "下标从 1 开始", "desc": "误以为数组第一个元素是 a[1]"},
        ],
        "practices": [
            {"title": "一维数组求平均", "difficulty": "入门", "desc": "下标 0~n-1"},
            {"title": "数组逆序输出", "difficulty": "进阶", "desc": "注意两端下标"},
        ],
    },
    37: {  # 二维数组
        "errors": [
            {"name": "行列写反", "desc": "把 a[i][j] 的行列搞混"},
            {"name": "初始化缺维", "desc": "二维数组初始化时列数不能省略"},
        ],
        "practices": [
            {"title": "矩阵转置", "difficulty": "进阶", "desc": "行列互换"},
        ],
    },
    38: {  # 字符数组
        "errors": [
            {"name": "忘留 '\\0' 空间", "desc": "存 n 个字符需要 n+1 个空间放结束符"},
        ],
        "practices": [
            {"title": "字符数组存字符串", "difficulty": "入门", "desc": "注意末尾 '\\0'"},
        ],
    },
    39: {  # 数组作为函数参数
        "errors": [
            {"name": "误以为传了整个数组", "desc": "数组名作参数实际退化为指针，长度丢失"},
            {"name": "形参漏写大小或指针", "desc": "形参写 int a[] 与 int *a 等价，别混"},
        ],
        "practices": [
            {"title": "数组名作为参数求和", "difficulty": "进阶", "desc": "理解数组退化为指针"},
        ],
    },
    40: {  # 数组排序算法
        "errors": [
            {"name": "冒泡内外层范围错", "desc": "内层比较次数或外层趟数写错"},
        ],
        "practices": [
            {"title": "冒泡排序", "difficulty": "进阶", "desc": "外层 n-1 趟，内层每次少比一个"},
            {"title": "选择排序", "difficulty": "挑战", "desc": "找最小并交换"},
        ],
    },
    41: {  # 数组查找算法
        "errors": [
            {"name": "线性查找边界", "desc": "循环边界写成 <= n 越界"},
            {"name": "二分查找边界", "desc": "low/high 更新写错导致死循环"},
        ],
        "practices": [
            {"title": "线性查找", "difficulty": "入门", "desc": "遍历找目标值"},
            {"title": "二分查找", "difficulty": "挑战", "desc": "注意 mid 与边界更新"},
        ],
    },

    # ---------- 第八章：指针（核心难点） ----------
    42: {  # 指针的概念与声明
        "errors": [
            {"name": "野指针未初始化", "desc": "声明了指针没指向有效内存就直接解引用"},
            {"name": "指针与地址混淆", "desc": "把指针本身和它指向的值搞混"},
        ],
        "practices": [
            {"title": "指针的声明与初始化", "difficulty": "入门", "desc": "int *p = &a; 再 *p 解引用"},
            {"title": "避免野指针", "difficulty": "进阶", "desc": "声明即初始化或置 NULL"},
        ],
    },
    43: {  # 指针变量的引用
        "errors": [
            {"name": "忘写 & 取地址符", "desc": "把变量的值传给指针形参，而不是地址"},
            {"name": "解引用 * 与声明 * 混淆", "desc": "int *p 里的 * 和 *p 里的 * 不是一回事"},
        ],
        "practices": [
            {"title": "用指针读写变量", "difficulty": "入门", "desc": "& 取地址、* 解引用"},
        ],
    },
    44: {  # 指针与数组
        "errors": [
            {"name": "数组名与指针混淆", "desc": "误以为数组名可以整体赋值或修改"},
            {"name": "指针越界", "desc": "指针移动超出数组范围"},
        ],
        "practices": [
            {"title": "指针遍历数组", "difficulty": "进阶", "desc": "*(p+i) 等价于 a[i]"},
            {"title": "指针与数组名区别", "difficulty": "进阶", "desc": "数组名不可被赋值"},
        ],
    },
    45: {  # 指针与函数
        "errors": [
            {"name": "传值忘加 &", "desc": "swap 用值传递，函数内改了外部没变"},
            {"name": "函数内改指向外部无效", "desc": "p = p->next 只改了形参自己的指向"},
            {"name": "返回值是局部变量地址", "desc": "返回了栈上局部变量的指针，已失效"},
        ],
        "practices": [
            {"title": "swap 用指针实现", "difficulty": "入门", "desc": "传 &x、&y，函数内改 *a、*b"},
            {"title": "函数修改多个返回值", "difficulty": "进阶", "desc": "通过指针带回多个结果"},
            {"title": "数组名作为参数传递", "difficulty": "进阶", "desc": "在函数里修改数组内容"},
        ],
    },
    46: {  # 字符串指针
        "errors": [
            {"name": "修改字符串常量", "desc": "char *s=\"abc\" 指向只读区，修改会崩"},
            {"name": "指针未分配空间", "desc": "char *s 没 malloc 就直接 strcpy"},
        ],
        "practices": [
            {"title": "字符串常量 vs 字符数组", "difficulty": "进阶", "desc": "理解只读区与可写区"},
        ],
    },
    47: {  # 指针数组与多级指针
        "errors": [
            {"name": "二级指针解引用层数错", "desc": "少写或多写一个 *"},
            {"name": "指针数组 vs 数组指针", "desc": "int *p[] 和 int (*p)[] 分不清"},
        ],
        "practices": [
            {"title": "二级指针修改一级指针", "difficulty": "挑战", "desc": "函数里改外部指针的指向"},
        ],
    },
    48: {  # 动态内存分配
        "errors": [
            {"name": "malloc 后忘 free", "desc": "借了内存不还，程序越跑占用越高，长时间运行会被拖死"},
            {"name": "忘判断 NULL", "desc": "malloc 失败返回 NULL 还继续用"},
            {"name": "free 后继续用", "desc": "悬空指针，free 后没置 NULL"},
        ],
        "practices": [
            {"title": "malloc 动态数组", "difficulty": "进阶", "desc": "malloc + 判断 NULL + free"},
            {"title": "realloc 扩容", "difficulty": "挑战", "desc": "注意 realloc 可能返回新地址"},
        ],
    },
    49: {  # 指针运算与指针常量
        "errors": [
            {"name": "指针加减步长错", "desc": "p+1 不是加 1 字节，是加一个类型大小"},
            {"name": "野指针运算", "desc": "对没初始化的指针做算术"},
        ],
        "practices": [
            {"title": "指针步长理解", "difficulty": "进阶", "desc": "p+1 移动 sizeof(type) 字节"},
        ],
    },

    # ---------- 第九章：字符串 ----------
    50: {  # 字符串的定义与存储
        "errors": [
            {"name": "字符数组与字符串常量混淆", "desc": "char a[] 可改，char *s 指向常量不可改"},
        ],
        "practices": [
            {"title": "字符串两种定义方式", "difficulty": "入门", "desc": "数组 vs 指针"},
        ],
    },
    51: {  # 字符串输入输出
        "errors": [
            {"name": "scanf/gets 越界", "desc": "没限制输入长度，溢出缓冲区"},
        ],
        "practices": [
            {"title": "安全的字符串输入", "difficulty": "进阶", "desc": "限制长度避免溢出"},
        ],
    },
    52: {  # 字符串处理函数
        "errors": [
            {"name": "strcpy 溢出", "desc": "目标缓冲区不够大"},
            {"name": "strcmp 返回值误用", "desc": "误以为 strcmp 相等返回 1，实际返回 0"},
        ],
        "practices": [
            {"title": "字符串比较与复制", "difficulty": "入门", "desc": "strcmp 返回 0 才相等"},
        ],
    },
    53: {  # 字符串应用
        "errors": [
            {"name": "忘 '\\0' 结尾", "desc": "手动拼字符串忘加结束符"},
        ],
        "practices": [
            {"title": "字符串反转", "difficulty": "进阶", "desc": "注意末尾 '\\0'"},
        ],
    },

    # ---------- 第十章：结构体与共用体 ----------
    54: {  # 结构体定义与使用
        "errors": [
            {"name": "定义忘分号", "desc": "struct 定义结尾的 ; 漏了"},
            {"name": ". 与 -> 混淆", "desc": "普通变量用 .，指针用 ->"},
        ],
        "practices": [
            {"title": "结构体定义与访问", "difficulty": "入门", "desc": "成员访问 . 与 ->"},
        ],
    },
    55: {  # 结构体数组
        "errors": [
            {"name": "成员访问", "desc": "结构体数组元素访问成员写错"},
        ],
        "practices": [
            {"title": "学生信息结构体数组", "difficulty": "进阶", "desc": "遍历结构体数组"},
        ],
    },
    56: {  # 结构体指针
        "errors": [
            {"name": "-> 用成 .", "desc": "结构体指针访问成员必须用 ->"},
        ],
        "practices": [
            {"title": "结构体指针传参", "difficulty": "进阶", "desc": "p->name 访问成员"},
        ],
    },
    57: {  # 共用体(union)
        "errors": [
            {"name": "共用体成员覆盖", "desc": "union 所有成员共享内存，写一个覆盖另一个"},
        ],
        "practices": [
            {"title": "union 内存共享", "difficulty": "进阶", "desc": "理解共用体成员互相覆盖"},
        ],
    },
    58: {  # 枚举类型(enum)
        "errors": [
            {"name": "枚举值理解", "desc": "enum 默认从 0 递增，可手动指定"},
        ],
        "practices": [
            {"title": "枚举定义星期", "difficulty": "入门", "desc": "enum 默认值"},
        ],
    },

    # ---------- 第十一章：文件操作 ----------
    59: {  # 文件的打开与关闭
        "errors": [
            {"name": "忘 fclose", "desc": "打开文件用完不关闭"},
            {"name": "fopen 忘判 NULL", "desc": "打开失败返回 NULL 还继续用"},
        ],
        "practices": [
            {"title": "打开与关闭文件", "difficulty": "入门", "desc": "fopen 判空 + fclose"},
        ],
    },
    60: {  # 文件的读写
        "errors": [
            {"name": "读写模式搞错", "desc": "用 r 模式却想写"},
        ],
        "practices": [
            {"title": "文件读写字符", "difficulty": "进阶", "desc": "fgetc/fputc"},
        ],
    },
    61: {  # 文件的格式化读写
        "errors": [
            {"name": "fscanf 与 scanf 混用", "desc": "文件格式化读写用 fscanf/fprintf"},
        ],
        "practices": [
            {"title": "文件格式化读写", "difficulty": "进阶", "desc": "fprintf/fscanf"},
        ],
    },
    62: {  # 文件的随机读写
        "errors": [
            {"name": "fseek 定位错误", "desc": "偏移量或起始位置写错"},
        ],
        "practices": [
            {"title": "fseek 随机读写", "difficulty": "挑战", "desc": "定位到指定位置读写"},
        ],
    },

    # ---------- 第十二章：预处理与高级特性 ----------
    63: {  # 宏定义与文件包含
        "errors": [
            {"name": "宏展开副作用", "desc": "带参宏没加括号，展开后优先级出错"},
            {"name": "头文件重复包含", "desc": "没加 include guard 导致重定义"},
        ],
        "practices": [
            {"title": "带参宏的括号", "difficulty": "进阶", "desc": "宏定义每个参数都加括号"},
        ],
    },
    64: {  # 条件编译
        "errors": [
            {"name": "条件编译判断错", "desc": "#ifdef 与 #if 的用法混淆"},
        ],
        "practices": [
            {"title": "条件编译调试开关", "difficulty": "进阶", "desc": "#ifdef DEBUG"},
        ],
    },
    65: {  # typedef与位域
        "errors": [
            {"name": "typedef 与 #define 混淆", "desc": "typedef 定义类型别名，不是文本替换"},
        ],
        "practices": [
            {"title": "typedef 定义类型别名", "difficulty": "入门", "desc": "typedef struct"},
        ],
    },
}

# ==================== 通用兜底 ====================
# 65 个知识点现已全部预置，正常不会再走到这里。
# 真走到时也不再输出「基础概念不清」这种读完等于没读的空话，
# 而是给一个**能立刻执行的动作**，并如实说明此处没收录错法。
_DEFAULT_PATTERN: dict = {
    "errors": [
        {"name": "此处暂无预置错法", "desc": "该知识点还没收录常见错法，先照抄下面的真题，再改一行看结果"},
    ],
    "practices": [
        {"title": "照抄真题并改动一行", "difficulty": "入门", "desc": "先抄对，再改一行，观察结果怎么变"},
    ],
}


def get_error_patterns(kp_id: int) -> dict:
    """获取指定知识点的错误模式与练习题；未预置时返回通用兜底。"""
    return ERROR_PATTERNS.get(kp_id, _DEFAULT_PATTERN)


def get_error_names(kp_id: int) -> List[str]:
    """便捷方法：只取错误模式名称列表。"""
    return [e["name"] for e in get_error_patterns(kp_id)["errors"]]


# ==================== 练习题挂真实题号（打通"建议 → 作答"） ====================
# 原 practices 只是{"title","difficulty","desc"}的文字描述 —— 学生看到了却没法点、
# 没法做，于是"推荐 → 作答 → 回流"这条闭环断在这里。以下把练习槽位解析成
# question_bank 里**真实可作答的题**（统一键 practice:Qxxx），使闭环成立。

DIFFICULTY_LADDER = ("入门", "进阶", "挑战")


def ladder_status(kp_id: int) -> Dict:
    """该知识点的难度阶梯供给：每档有几道内容题。"""
    from utils.question_bank import QUESTIONS

    counts = {d: 0 for d in DIFFICULTY_LADDER}
    for q in QUESTIONS:
        if int(q["kp_id"]) == int(kp_id) and q.get("difficulty") in counts:
            counts[q["difficulty"]] += 1
    available = [d for d in DIFFICULTY_LADDER if counts[d] > 0]
    return {
        "counts": counts,
        "available_levels": available,
        "complete": len(available) == len(DIFFICULTY_LADDER),
        "total": sum(counts.values()),
    }


def _chip_title(slot: Dict, q: Dict) -> str:
    """练习 chip 的标题：优先用人工槽位标题，其次错因标签，最后才退回题干首行。

    退回题干时必须**在词边界收尾**：题干首行常常是代码片段（如
    `char s[10]; scanf("%s", s);`），硬截 24 字会切出「char s[10]; scanf("%s」
    这种半截标识符——既难读，也像是界面坏了。
    """
    title = (slot.get("title") or "").strip()
    if title:
        return title
    ep = (q.get("error_pattern") or "").strip()
    if ep:
        return ep
    first = (q.get("stem") or "").strip().split("\n")[0].strip()
    # 题干首行若明显是代码语句（含分号/花括号），直接退回题号：
    # 「int x = 5;」这种碎片既不像题干也不像主题，放在 chip 上只会让人困惑。
    if any(ch in first for ch in ';{}'):
        return f"真题 {q['id']}"
    if len(first) > 16:
        cut = first[:16]
        sp = cut.rfind(' ')                          # 尽量在空格处断开
        if sp >= 8:
            cut = cut[:sp]
        first = cut.rstrip(' ,;=+-*/()[]{}') + '…'
    return first or f"真题 {q['id']}"


def resolve_practices(kp_id: int, limit: int = 3) -> List[Dict]:
    """把该知识点的练习槽位解析成**带真实题号**的可作答练习。

    取题策略：先按 入门 → 进阶 → 挑战 阶梯各取一道（保证阶梯尽量完整），
    不足 limit 时用该 KP 剩余题目补齐。题号用统一键，禁止裸 id 跨模块传递。

    该 KP 若无任何内容题，则退回原始文字描述并标 has_question=False，
    让调用方（和前端）能如实展示"此处暂无可作答题"。
    """
    from utils.item_master import make_key
    from utils.question_bank import QUESTIONS

    kp_id = int(kp_id)
    slots = get_error_patterns(kp_id)["practices"]
    pool = [q for q in QUESTIONS if int(q["kp_id"]) == kp_id]

    if not pool:
        return [{
            "question_id": None,
            "title": s.get("title", ""),
            "difficulty": s.get("difficulty"),
            "desc": s.get("desc", ""),
            "stem": None,
            "has_question": False,
        } for s in slots[:limit]]

    picked: List[Dict] = []
    for level in DIFFICULTY_LADDER:                 # 先铺满阶梯
        for q in pool:
            if q["difficulty"] == level and q not in picked:
                picked.append(q)
                break
    for q in pool:                                  # 再用剩余题补齐
        if len(picked) >= limit:
            break
        if q not in picked:
            picked.append(q)

    out = []
    for i, q in enumerate(picked[:max(limit, len(DIFFICULTY_LADDER))]):
        slot = slots[i] if i < len(slots) else {}
        out.append({
            "question_id": make_key("practice", q["id"]),
            "title": _chip_title(slot, q),
            "difficulty": q["difficulty"],
            "desc": slot.get("desc") or (q.get("error_pattern") or ""),
            "stem": q["stem"],
            "options": q.get("options"),
            "error_pattern": q.get("error_pattern"),
            "analysis": q.get("analysis"),
            "has_question": True,
        })
    return out


def get_error_patterns_resolved(kp_id: int, limit: int = 3) -> Dict:
    """带真实题号的错误模式 + 练习题 + 阶梯供给状态（处方接口用这个）。

    新增 "kit"（学习补丁卡）：人话类比 / 考场陷阱 / 可背口诀 / ❌✅ 代码对照，
    以及一道**真实真题**（题干 + 解析）。旧字段一律保留，前端旧路径不受影响。
    兼容性：kit 为纯新增字段，删掉它不影响任何既有消费方。
    """
    pat = get_error_patterns(kp_id)
    pq = resolve_practices(kp_id, limit)
    # 「考场长这样」避开下方「现在就练」已列出的题，同一道题不重复出现
    used_raw = set()
    for p in pq:
        qid = p.get("question_id")
        if qid:
            try:
                from utils.item_master import split_key
                used_raw.add(split_key(qid)[1])
            except Exception:                     # noqa: BLE001  统一键异常时退化为不排除
                pass
    try:
        from utils.study_kit import build_kit
        kit = build_kit(kp_id, exclude_ids=used_raw)
    except Exception as _e:                       # noqa: BLE001
        kit = None                                 # 补丁卡不可用时不影响处方主体功能
    return {
        "errors": pat["errors"],
        "practices": pat["practices"],                  # 保留原文字槽位（向后兼容）
        "practice_questions": pq,
        "ladder": ladder_status(kp_id),
        "kit": kit,
    }


if __name__ == "__main__":
    # 自检：统计已预置的知识点数
    print(f"已预置错误模式的知识点：{len(ERROR_PATTERNS)} 个")
    for kp_id in [27, 29, 44, 45, 48]:
        p = get_error_patterns(kp_id)
        print(f"\n知识点 {kp_id}:")
        print("  错误模式:", "、".join(e['name'] for e in p['errors']))
        print("  练习题:", "、".join(x['title'] for x in p['practices']))
    print("\n兜底示例 (kp=1):", get_error_names(1))

    # 自检：练习槽位 -> 真实题号
    print("\n[自检] 练习槽位解析为真实可作答题")
    resolved_total = 0
    kp_without = []
    for kp in sorted(ERROR_PATTERNS):
        rq = resolve_practices(kp)
        n = sum(1 for r in rq if r["has_question"])
        resolved_total += n
        if n == 0:
            kp_without.append(kp)
    print(f"  已预置 KP 共 {len(ERROR_PATTERNS)} 个，解析出可作答题 {resolved_total} 道")
    print(f"  无法解析（该 KP 无内容题）的 KP：{kp_without or '无'}")

    for kp in (45, 48):
        st = ladder_status(kp)
        rq = resolve_practices(kp)
        print(f"  KP{kp} 阶梯={dict(st['counts'])} complete={st['complete']}")
        for r in rq:
            print(f"    {r['question_id']:<16} [{r['difficulty']}] {r['title']}")

    try:
        from utils.item_master import require_practice_key
        require_practice_key("practice:Q027")
        print("  [自检] require_practice_key('practice:Q027') 通过")
        try:
            require_practice_key("examset:351")
            raise SystemExit("  [自检失败] 非练习源未被拦截！")
        except Exception as e:      # noqa: BLE001
            print(f"  [自检] 非练习源拦截正常：{e}")
    except ImportError:
        pass
