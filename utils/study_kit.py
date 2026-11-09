"""
C 语言「学习补丁卡」内容库
================================
处方的旧版学习推荐只给「错因名 + 一句陈述」（如「指针加减步长错 / p+1 不是加 1
字节」），读起来像教科书目录，读完记不住、也不知道下一步做什么。

本模块为**每个知识点**提供一张「补丁卡」，固定 5 个槽位，全部用学生看得懂的话：

  say       一句话人话  —— 用生活里能对上号的比喻，说清这东西到底干什么
  trap      考场陷阱    —— 考试时最容易在哪一步栽跟头（具体到动作，不是概念）
  mnemonic  背这一句    —— 不超过 16 字的口诀，能念出来就能记住
  demo      ❌/✅ 对照  —— 三五行的代码对照，看清「你会怎么写 / 该怎么写」
  exam      考场长这样  —— 题库里的**真实真题**题干 + 官方解析（不编造题目）

设计约束：
- 只加不删：错误模式 errors / 练习 practices 等旧字段一律保留，前端旧路径不受影响。
- 内容来源可追溯：say/trap/mnemonic/demo 为人工编写（非 LLM 实时生成）；
  exam 一律取自 utils.question_bank 的真实题目，因此**必然可核对**。
- 未预置的知识点走 _derive() 派生兜底：用真题题干 + 解析拼出具体内容，
  绝不留「基础概念不清」这类读完等于没读的空话。

对外接口：
- get_kit(kp_id)          -> 预置补丁内容 or None
- build_kit(kp_id, ...)   -> 组装好的完整补丁卡（含真题与来源标注）
"""

import os
import sys
from typing import Dict, List, Optional

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 难度 → 预计动手耗时（分钟）。用于把「做题」变成可安排时间的具体动作。
MINUTES = {"入门": 5, "进阶": 10, "挑战": 20}

KITS: Dict[int, dict] = {
    # ---------- 第一章：C语言基础入门 ----------
    1: {
        "say": "写 C 程序像做菜：.c 文件是菜谱，编译器是厨师，.exe 端上桌才能吃。菜谱本身不能直接吃。",
        "trap": "双击 .c 文件发现打不开，以为装错了——它必须先编译才能跑。",
        "mnemonic": "先编译，后运行，两步不能省。",
        "demo": {
            "bad": "双击 main.c\n// 打不开：源码不是可执行文件",
            "good": "gcc main.c -o main.exe\n./main.exe",
            "note": ".c 是给编译器看的，.exe 才是给系统跑的。",
        },
    },
    2: {
        "say": "main 函数是程序的「大门」，程序一定从 main 的第一行开始走，走完就结束。",
        "trap": "把 main 拼错（Main / mian），编译直接不过，一上手就卡住。",
        "mnemonic": "一个程序一个门，门牌叫 main。",
        "demo": {
            "bad": "void Main() { }\n// 大小写拼错，链接不到入口",
            "good": "int main(void) {\n    return 0;\n}",
            "note": "记住返回类型是 int，结尾 return 0 表示正常退出。",
        },
    },
    3: {
        "say": "给变量起名像给孩子取名：只能用字母、数字、下划线，不能数字打头，也不能跟 int、if 这种「族谱上的名字」重名。",
        "trap": "变量起名 count1 可以，起名 1count 或 int 就直接编译报错。",
        "mnemonic": "数字不打头，关键字不沾边。",
        "demo": {
            "bad": "int int = 5;\nint 2nd = 6;",
            "good": "int count = 5;\nint second = 6;",
            "note": "关键字有 32 个，常用的 int/if/for/while/return 都不能当名字。",
        },
    },
    4: {
        "say": "C 只认几种「容器」：装整数用 int、装小数用 float/double、装单个字符用 char。选错容器，东西就被压坏了。",
        "trap": "用 int 装小数，小数点后面的部分被直接砍掉，而且不报错——最阴的一类错。",
        "mnemonic": "整数 int、小数 double、字符 char。",
        "demo": {
            "bad": "int price = 9.9;\n// price 实际是 9，不报错",
            "good": "double price = 9.9;",
            "note": "不报错 ≠ 正确，类型选错是静默出错。",
        },
    },
    5: {
        "say": "变量是「贴了标签的储物格」：先声明（开格子、贴标签），再往里放东西。常量则是写死了不许改的值。",
        "trap": "在用到变量之后才声明它，或把声明写在语句中间（老的 C 标准不允许）。",
        "mnemonic": "先声明，再使用，顺序不能倒。",
        "demo": {
            "bad": "printf(\"%d\", x);\nint x = 1;",
            "good": "int x = 1;\nprintf(\"%d\", x);",
            "note": "编译器是顺序读代码的，读到 printf 时还不知道 x 是谁。",
        },
    },
    # ---------- 第二章：基本数据类型 ----------
    6: {
        "say": "整型是不同容量的箱子：short 小、int 中、long 大。装不下会「溢出」，数值直接翻成负数。",
        "trap": "题目算阶乘、斐波那契这类大数，还在用 int，结果变负。",
        "mnemonic": "短小长大，溢出翻符号。",
        "demo": {
            "bad": "int s = 2147483647 + 1;\n// 溢出成 -2147483648",
            "good": "long long s = 2147483647LL + 1;",
            "note": "int 上限约 21 亿，超过就换 long long。",
        },
    },
    7: {
        "say": "小数在计算机里是「近似值」，像用 10 个格子去量 1/3 永远量不准，所以 0.1+0.2 不等于 0.3。",
        "trap": "用 == 比较两个小数，永远得到假，然后怀疑自己算错了。",
        "mnemonic": "浮点别比等号，比差小于 eps。",
        "demo": {
            "bad": "if (0.1 + 0.2 == 0.3)\n// 永远不成立",
            "good": "if (fabs(0.1 + 0.2 - 0.3) < 1e-6)\n// 成立",
            "note": "差小于一个极小量就当作相等。",
        },
    },
    8: {
        "say": "char 里装的其实是字符的「编号」（ASCII 码）：'A' 是 65，'0' 是 48。所以字符能参与加减。",
        "trap": "把字符 '0' 当成数字 0，或者把 'A' 直接当 65 用却写成 A。",
        "mnemonic": "字符本质是编号，'0' 不等于 0。",
        "demo": {
            "bad": "int n = '0';\n// n 是 48，不是 0",
            "good": "int n = c - '0';\n// 用编号相减，才拿到真正的数字",
            "note": "数字字符转数字，永远用 c - '0'。",
        },
    },
    9: {
        "say": "不同类型一起算，C 会偷偷把「小的」自动升级成「大的」；想反过来（比如小数变整数）必须自己写强制转换，否则截断。",
        "trap": "5/2 想得到 2.5，却只得到 2——因为右边两个都是整数，先整除再赋值。",
        "mnemonic": "小升大自动，大降小要写。",
        "demo": {
            "bad": "double r = 5 / 2;\n// r 是 2.0",
            "good": "double r = 5 / 2.0;\n// r 是 2.5",
            "note": "除号两边只要有一个是小数，结果才是小数。",
        },
    },
    10: {
        "say": "同一个局部的变量放在哪块内存，决定它活多久：auto 随函数走，static 能活到程序结束，register 让编译器放快一点。",
        "trap": "以为函数里的 static 变量每次调用都会重置成 0——它其实记得上一次的值。",
        "mnemonic": "static 记一辈子，auto 出函数就没。",
        "demo": {
            "bad": "int f(void) { int n = 0; return ++n; }\n// 每次都返回 1",
            "good": "int f(void) { static int n = 0; return ++n; }\n// 依次 1、2、3",
            "note": "static 只初始化一次，之后一直保留。",
        },
    },
    11: {
        "say": "sizeof 是「拿尺子量尺寸」，量出来的是字节数，不是元素个数；而且它在编译期就算好了。",
        "trap": "想求数组长度，却把数组传进了函数——数组退化成指针，sizeof 量出来的是指针大小。",
        "mnemonic": "sizeof 量字节，不是量个数。",
        "demo": {
            "bad": "int a[10];\nint *p = a;\nsizeof(p) / sizeof(int);\n// 指针 8 字节 → 得到 2",
            "good": "sizeof(a) / sizeof(a[0]);\n// 40 / 4 = 10",
            "note": "求长度必须在数组还是「数组」的地方算。",
        },
    },
    # ---------- 第三章：运算符与表达式 ----------
    12: {
        "say": "算术运算和数学一样，只有一处不同：两个整数相除，结果会被直接砍掉小数部分。",
        "trap": "对小数用 % 求余（% 只认整数），或者 7/2 忘了要 3.5。",
        "mnemonic": "整数相除只留商，取余看 %。",
        "demo": {
            "bad": "double r = 7 % 2.0;\n// 编译错误：% 不能用于小数",
            "good": "int q = 7 / 2;    // 3\nint r = 7 % 2;    // 1",
            "note": "商与余数配合，才能还原出原来的数。",
        },
    },
    13: {
        "say": "= 是「把右边的东西塞进左边」，不是数学上的相等；判断相等要用两个等号 ==。",
        "trap": "条件里把 == 写成 =，编译不报错，条件永远为真——最难查的一类错。",
        "mnemonic": "等号一个赋值，两个比较。",
        "demo": {
            "bad": "if (a = 5)\n// 恒为真，且把 a 改成 5",
            "good": "if (a == 5)",
            "note": "写完条件读一遍：这里是要「赋值」还是「比较」？",
        },
    },
    14: {
        "say": "关系运算的结果只有两个值：真就是 1，假就是 0，没有第三种结果。",
        "trap": "写成 0 < a < 10，看着像数学区间，实际是先算 (0<a) 得到 0 或 1，再和 10 比，恒为真。",
        "mnemonic": "真就是 1，假就是 0。",
        "demo": {
            "bad": "if (0 < a < 10)\n// 恒为真",
            "good": "if (0 < a && a < 10)",
            "note": "区间必须用 && 拆成两个比较。",
        },
    },
    15: {
        "say": "&& 是「两个都得满足」，|| 是「满足一个就行」，! 是「反过来说」。前面结论一定，后面就不算了（短路）。",
        "trap": "把逻辑与写成按位与 & —— 后面那半段会被强行算完，指针为空时就崩。",
        "mnemonic": "与要全真，或只一真。",
        "demo": {
            "bad": "if (p != NULL & p->x > 0)\n// 会算 p->x，p 为空则崩",
            "good": "if (p != NULL && p->x > 0)\n// 短路保护",
            "note": "判空 + 取值，中间必须是 &&。",
        },
    },
    16: {
        "say": "位运算是直接对二进制的每一位动手，常用来做「开关标志位」：按位置 1 叫置位，按位查 0/1 叫检测。",
        "trap": "把 & | 和逻辑 && || 混用；或者忘了位运算优先级比 == 低，没加括号。",
        "mnemonic": "按位不变位，左移等于翻倍。",
        "demo": {
            "bad": "if (flag & FLAG_ON == 1)\n// 实际是 flag & (FLAG_ON==1)",
            "good": "if ((flag & FLAG_ON) != 0)",
            "note": "位运算和比较混在一起，一律加括号。",
        },
    },
    17: {
        "say": "a ? b : c 是「三目」，一行里做二选一；逗号运算符则是从左到右依次算，只取最后一个的值。",
        "trap": "printf 里连着写 (1,2,3)，以为会打印三个，实际只打最后一个。",
        "mnemonic": "三目选一个，逗号取最后。",
        "demo": {
            "bad": "printf(\"%d\", (1, 2, 3));\n// 输出 3",
            "good": "int m = (a > b) ? a : b;\n// 取较大者",
            "note": "逗号表达式少用，容易读错。",
        },
    },
    18: {
        "say": "一行里有好几个运算符时，谁先算由「优先级」定；记不住不要紧，加括号永远不亏。",
        "trap": "*p++ 到底是先取 *p 还是先 p++？读错顺序，整个表达式就反了。",
        "mnemonic": "拿不准，就加括号。",
        "demo": {
            "bad": "int y = *p++;\n// 先取 *p，然后 p 往后挪一格",
            "good": "int y = (*p)++;\n// 把 p 指向的数值加 1",
            "note": "括号放在哪，语义完全不同。",
        },
    },
    # ---------- 第四章：输入输出 ----------
    19: {
        "say": "printf 像填空：%d 填整数、%f 填小数、%c 填单个字符、%s 填字符串。格式符和后面的东西必须一一对上。",
        "trap": "用 %d 去打一个 double，屏幕上蹦出一串乱码或 0。",
        "mnemonic": "格式符，要跟类型配对。",
        "demo": {
            "bad": "printf(\"%d\", 3.14);\n// 乱码",
            "good": "printf(\"%f\", 3.14);\nprintf(\"%d\", 42);",
            "note": "一个格式符对一个参数，数量也要一样。",
        },
    },
    20: {
        "say": "scanf 是「把值送到变量的地址」，所以每个普通变量前面都要加 &，告诉它东西往哪儿送。",
        "trap": "忘了写 &，程序可能当堂崩掉；或者 %.2f 但传了 int 的地址。",
        "mnemonic": "scanf 要地址，字符串除外。",
        "demo": {
            "bad": "int n;\nscanf(\"%d\", n);\n// 缺 &，崩",
            "good": "int n;\nscanf(\"%d\", &n);",
            "note": "数组名本身就是地址，所以 char s[10] 用 scanf(\"%s\", s) 不加 &。",
        },
    },
    21: {
        "say": "getchar/putchar 一次只搬运一个字符，连回车、空格也算一个字符，照收不误。",
        "trap": "刚 scanf 完数字，紧接着 getchar，结果拿到的是上一行残留的换行符。",
        "mnemonic": "一个字符一个坑，回车也是字符。",
        "demo": {
            "bad": "scanf(\"%d\", &n);\nchar c = getchar();\n// c 是上一次的换行",
            "good": "scanf(\"%d\", &n);\ngetchar();            /* 先吃掉换行 */\nchar c = getchar();",
            "note": "数字 → 字符切换时，先清掉残留的换行。",
        },
    },
    22: {
        "say": "读字符串有两条路：scanf(\"%s\") 方便但一遇空格就停；fgets 能读整行，还能限长，更安全。",
        "trap": "用 scanf(\"%s\") 读一个很长的人名，缓冲区溢出，程序直接崩。",
        "mnemonic": "%s 遇空格停，整行用 fgets。",
        "demo": {
            "bad": "char s[10];\nscanf(\"%s\", s);\n// 输入 20 个字符 → 越界",
            "good": "char s[10];\nfgets(s, sizeof(s), stdin);",
            "note": "fgets 把上限写进去，越不了界。",
        },
    },
    # ---------- 第五章：控制结构 ----------
    23: {
        "say": "if 就是「如果……就……」，else 负责兜住剩下的情况，像岔路口二选一。",
        "trap": "条件里写了一个 = 号，程序跑起来总是走 if 那一条，怎么改数据都一样。",
        "mnemonic": "赋值一个等号，判断两个等号。",
        "demo": {
            "bad": "if (a = 1) { }\nelse { }",
            "good": "if (a == 1) { }\nelse { }",
            "note": "多层 if 嵌套时，else 总是配最近的、还没配过的 if——拿不准就加花括号。",
        },
    },
    24: {
        "say": "switch 是「多岔路口」，每个 case 后面必须 break 刹车，否则会顺着往下把后面的分支也执行一遍。",
        "trap": "漏写 break（case 穿透），输入 1 却把 1、2、3 的结果全打了一遍。",
        "mnemonic": "case 后面跟 break。",
        "demo": {
            "bad": "case 1: printf(\"一\");\ncase 2: printf(\"二\");\n// 输入 1 会输出「一二」",
            "good": "case 1: printf(\"一\"); break;\ncase 2: printf(\"二\"); break;",
            "note": "default 收尾，处理没列出的情况。",
        },
    },
    25: {
        "say": "while 是「只要条件成立就一直做」，所以循环体里必须有办法让条件最终变假。",
        "trap": "忘了写 i++，循环条件永远成立，程序卡死不返回——心里想着写了，代码里其实没有。",
        "mnemonic": "循环体里要动条件。",
        "demo": {
            "bad": "while (i < 10) {\n    sum += i;\n}\n// i 永远不变 → 死循环",
            "good": "while (i < 10) {\n    sum += i;\n    i++;\n}",
            "note": "写完 while 先问一句：谁负责让条件变假？",
        },
    },
    26: {
        "say": "do-while 是「先做一次，再问要不要继续」——循环体至少执行一遍，和 while 的差别就在这。",
        "trap": "while(条件) 后面漏写分号，编译报错；或者把它当 while 用，多做了一轮。",
        "mnemonic": "先做后判，至少一遍。",
        "demo": {
            "bad": "do { x++; }\nwhile (x < 5)\n// 漏分号",
            "good": "do { x++; } while (x < 5);",
            "note": "要「至少执行一次」的场景（如输入校验）才用它。",
        },
    },
    27: {
        "say": "for 把「初始化、判断、更新」三件事挤在一行写完，是最不容易写漏的循环。",
        "trap": "三个部分之间用了逗号；或者边界写成 i <= n，多跑一轮越界。",
        "mnemonic": "三段用分号隔开。",
        "demo": {
            "bad": "for (i = 0, i < n, i++)\n// 用逗号，编译不过",
            "good": "for (i = 0; i < n; i++)\n// 遍历 0 ~ n-1",
            "note": "遍历 n 个元素就是 i 从 0 到 n-1。",
        },
    },
    28: {
        "say": "break 是「这个循环我不干了，整个退出」；continue 是「这一轮跳过，下一轮接着来」。",
        "trap": "两层循环里想一次全跳出，只写了一个 break，结果只跳出了内层。",
        "mnemonic": "break 出圈，continue 跳过本轮。",
        "demo": {
            "bad": "for (i...) for (j...)\n    if (found) break;\n// 只跳出内层",
            "good": "int ok = 0;\nfor (i...) { for (j...) if (found) { ok = 1; break; }\n             if (ok) break; }",
            "note": "break 只管最近的那一层。",
        },
    },
    29: {
        "say": "嵌套循环是「外面的转一步，里面转满一整圈」；goto 能直接跳到标记处，但除了跳出多层循环，尽量别用。",
        "trap": "内层循环用的计数器，每轮开始前忘了归零，第二圈直接空转。",
        "mnemonic": "外层走一步，内层跑全程。",
        "demo": {
            "bad": "for (i = 0; i < 3; i++)\n    for (j = i; j < 3; j++)\n// j 跟着 i 走，不是每次都从 0 开始",
            "good": "for (i = 0; i < 3; i++)\n    for (j = 0; j < 3; j++)\n// 每个 i 都完整跑一遍 j",
            "note": "画表格最直观：外层是行，内层是列。",
        },
    },
    # ---------- 第六章：函数 ----------
    30: {
        "say": "函数是把一段代码打包起来、起个名字，用之前先「声明」一下，告诉编译器它的长相。",
        "trap": "在 main 里调了一个下面才定义的函数，又没提前声明，编译直接报未定义。",
        "mnemonic": "先声明，后调用。",
        "demo": {
            "bad": "int main(void) { f(); }\nint f(void) { return 1; }\n// 用到时 f 还不存在",
            "good": "int f(void);          /* 先声明 */\nint main(void) { f(); }\nint f(void) { return 1; }",
            "note": "声明（长什么样）和定义（具体干什么）是两件事。",
        },
    },
    31: {
        "say": "参数是「递进去的原料」，返回值是「拿出来的成品」，两头的类型必须一一对上。",
        "trap": "函数声明成 void，里面却写了 return 1；或者形参写 int，实参传了 double。",
        "mnemonic": "形参实参类型要对上。",
        "demo": {
            "bad": "void f(void) { return 1; }\n// 有返回值却声明 void",
            "good": "int f(void) { return 1; }",
            "note": "C 只做值传递：函数里改形参，改不到外面。",
        },
    },
    32: {
        "say": "一个函数里可以调另一个函数，调用时内存里叠一层，返回时再一层层退回来。",
        "trap": "写函数名时忘了加括号，那取到的是函数地址，不是调用结果。",
        "mnemonic": "调用函数，记得加括号。",
        "demo": {
            "bad": "int y = f;\n// y 变成了函数地址",
            "good": "int y = f();",
            "note": "括号是「现在就去执行」的意思。",
        },
    },
    33: {
        "say": "递归就是函数自己调用自己，像剥洋葱——但必须先写清楚「剥到哪一层就停」。",
        "trap": "忘了写终止条件（base case），函数一层层调下去，栈溢出崩溃。",
        "mnemonic": "先写出口，再写自己。",
        "demo": {
            "bad": "int f(int n) { return n * f(n - 1); }\n// 停不下来",
            "good": "int f(int n) {\n    if (n <= 1) return 1;\n    return n * f(n - 1);\n}",
            "note": "写递归的第一步永远是写 if 出口。",
        },
    },
    34: {
        "say": "局部变量只在函数里面活着，全局变量整个程序都能看见；名字一样时，近的那个（局部）说了算。",
        "trap": "以为在函数里改了全局变量，其实顺手多写了一个 int，定义了一个新的局部变量。",
        "mnemonic": "同名时，局部遮住全局。",
        "demo": {
            "bad": "int x = 1;\nvoid f(void) { int x = 2; }\n// 全局 x 还是 1",
            "good": "int x = 1;\nvoid f(void) { x = 2; }\n// 全局 x 变成 2",
            "note": "多写一个类型名，就多了一个新变量。",
        },
    },
    35: {
        "say": "函数默认是「外部」的，别的 .c 文件也能用；前面加个 static 就变成「内部」函数，只有本文件能看见。",
        "trap": "两个文件里各写了一个同名函数，链接时重复定义报错。",
        "mnemonic": "static 关上门，只给本文件看。",
        "demo": {
            "bad": "/* a.c 与 b.c 都写了 int f(void) */\n// 链接报重定义",
            "good": "static int f(void) { }\n// 只在 a.c 内可见，不冲突",
            "note": "只在本文件用到的工具函数，都加 static。",
        },
    },
    # ---------- 第七章：数组 ----------
    36: {
        "say": "数组是一排连续的格子，编号从 0 开始。想拿第 n 个元素，下标要写 n-1。",
        "trap": "习惯性从 1 开始存、写到 a[n]，越界踩坏别的数据，程序时好时坏。",
        "mnemonic": "下标从 0 开始，最大到 n-1。",
        "demo": {
            "bad": "int a[5];\nfor (i = 1; i <= 5; i++) a[i] = 0;\n// a[5] 越界",
            "good": "int a[5];\nfor (i = 0; i < 5; i++) a[i] = 0;",
            "note": "数组长度 5，合法下标只有 0、1、2、3、4。",
        },
    },
    37: {
        "say": "二维数组就是一张表格：a[i][j] 里 i 是行号、j 是列号，第 i 行第 j 列。",
        "trap": "把行列写反；或者初始化时只写了行数不写列数——列数在 C 里是不能省的。",
        "mnemonic": "先行后列，列数不能省。",
        "demo": {
            "bad": "int a[][3] = {{1,2,3},{4,5,6}};\nint x = a[0][3];\n// 第 0 行只有 3 列",
            "good": "int x = a[0][2];\n// 第 0 行第 2 列，值是 3",
            "note": "下标还是从 0 开始，别用「第几个」的数直接当索引。",
        },
    },
    38: {
        "say": "C 里的字符串就是「一串字符 + 末尾一个 \\0」，那个 \\0 是结束标记，看不见但必须留位置。",
        "trap": "想存 3 个字符就开了 3 个格子，\\0 没地方放，后面的输出带着乱码。",
        "mnemonic": "字符串尾巴藏着一个 \\0。",
        "demo": {
            "bad": "char s[3] = \"abc\";\n// 放不下 \\0",
            "good": "char s[4] = \"abc\";\n// a b c \\0 刚好 4 格",
            "note": "存 n 个字符，至少要 n+1 个格子。",
        },
    },
    39: {
        "say": "数组传进函数时会「退化成指针」，函数里只知道起始地址，不知道有多长。",
        "trap": "在函数里用 sizeof(a)/sizeof(a[0]) 求长度，得到的是指针大小除以 4，结果永远是 2。",
        "mnemonic": "传数组，要把长度一起传。",
        "demo": {
            "bad": "void f(int a[]) {\n    int n = sizeof(a) / sizeof(a[0]);\n}\n// n 恒为 2",
            "good": "void f(int a[], int n) { }",
            "note": "长度必须在调用处用真正的数组算好再传进来。",
        },
    },
    40: {
        "say": "排序就是反复比较、该换就换：冒泡是相邻两个比，选择是每轮挑出最小的放前面。",
        "trap": "内层循环的边界没跟着外层走，多比了已经排好的部分；或者外层只跑了 n-1 趟写成 n 趟。",
        "mnemonic": "冒泡比邻居，选择挑最小。",
        "demo": {
            "bad": "for (i = 0; i < n; i++)\n  for (j = 0; j < n; j++)\n// 多比了很多趟",
            "good": "for (i = 0; i < n - 1; i++)\n  for (j = 0; j < n - 1 - i; j++)",
            "note": "每跑完一轮，末尾就多排好一个，内层可以少比一个。",
        },
    },
    41: {
        "say": "查找有两条路：挨个试的叫线性查找；每次都砍掉一半的叫二分查找——但二分要求数组先排好序。",
        "trap": "二分查找里 low 更新写成 low = mid（而不是 mid+1），区间不再缩小，直接死循环。",
        "mnemonic": "二分先排序，更新要 ±1。",
        "demo": {
            "bad": "if (a[mid] < k) low = mid;\nelse high = mid;\n// 区间卡住不动 → 死循环",
            "good": "if (a[mid] < k) low = mid + 1;\nelse if (a[mid] > k) high = mid - 1;\nelse return mid;",
            "note": "每次都必须真正缩小一半，否则循环永远出不来。",
        },
    },
    # ---------- 第八章：指针 ----------
    42: {
        "say": "指针就是「存地址的变量」：它自己不装数据，装的是数据住在哪儿——像门牌号，不是房子。",
        "trap": "刚声明一个指针就 *p = 5，还没让它指向任何地方（野指针），程序当场崩。",
        "mnemonic": "指针存地址，* 取值，& 取地址。",
        "demo": {
            "bad": "int *p;\n*p = 5;\n// 野指针，指向未知地址",
            "good": "int x;\nint *p = &x;\n*p = 5;\n// p 指向 x，x 变成 5",
            "note": "指针必须先「指向哪儿」，再「用」。",
        },
    },
    43: {
        "say": "* 和 & 是一对方向相反的操作：& 是问「你住哪儿」，* 是拿着地址「去那儿取东西」。",
        "trap": "多级指针时 * 的个数数错：pp 要取到最终的值，得写 **pp。",
        "mnemonic": "& 拿地址，* 取内容。",
        "demo": {
            "bad": "int **pp;\nint x = *pp;\n// 漏了一层 *",
            "good": "int x = 1;\nint *p = &x;\nint **pp = &p;\nint y = **pp;\n// y = 1",
            "note": "几级指针，就要写几个 * 才回到值。",
        },
    },
    44: {
        "say": "数组名其实就是第一个元素的地址，所以 a[i] 和 *(a+i) 是同一件事的两种写法。",
        "trap": "拿数组名做 a++，编译不过——数组名是常量地址，不能改。",
        "mnemonic": "a[i] 就是 *(a + i)。",
        "demo": {
            "bad": "int a[3];\na++;\n// 数组名不能自增",
            "good": "int *p = a;\np++;\n// 指针可以往后挪",
            "note": "要移动就换成指针，别动数组名。",
        },
    },
    45: {
        "say": "C 是「值传递」：函数拿到的只是副本，改副本改不到原件。想让函数改外面的变量，就得把地址传进去。",
        "trap": "写了 void swap(int a, int b)，主函数里的两个数纹丝不动，以为函数没执行。",
        "mnemonic": "要改外面，就传地址。",
        "demo": {
            "bad": "void inc(int n) { n++; }\n// 外面的数不变",
            "good": "void inc(int *n) { (*n)++; }\n// 调用 inc(&x)，x 才变",
            "note": "参数前多写一个 *，调用时多写一个 &，成对出现。",
        },
    },
    46: {
        "say": "char *s = \"abc\" 里的 \"abc\" 放在只读区，只准看、不准改；真要改就得用字符数组。",
        "trap": "对字符串字面量动手赋值，编译能过，运行直接崩。",
        "mnemonic": "字面串只读，要改就开数组。",
        "demo": {
            "bad": "char *s = \"abc\";\ns[0] = 'A';\n// 运行崩溃",
            "good": "char s[] = \"abc\";\ns[0] = 'A';\n// 变成 \"Abc\"",
            "note": "带 * 的指向只读区，带 [] 的是自己的数组。",
        },
    },
    47: {
        "say": "指针数组是「一排存地址的格子」，像命令行参数 char *argv[]；多级指针则是「套娃」，两级指针能改一级指针本身。",
        "trap": "把 char *a[3]（3 个指针）和 char (*a)[3]（1 个指针，指向 3 元数组）搞混。",
        "mnemonic": "[] 优先于 *：先数组，后指针。",
        "demo": {
            "bad": "char (*a)[3];\n// 一个指针，指向含 3 个 char 的数组",
            "good": "char *a[3];\n// 3 个元素，每个都是 char*",
            "note": "加括号才改变结合顺序，这是唯一的区别。",
        },
    },
    48: {
        "say": "malloc 是当场向系统借一块内存，用完了必须 free 还回去；借了不还，程序越跑越胖（内存泄漏）。",
        "trap": "malloc 之后不判 NULL 就直接用，或者忘了 free；更糟的是 free 之后还接着用。",
        "mnemonic": "malloc 配 free，成对出现。",
        "demo": {
            "bad": "int *p = malloc(sizeof(int));\n*p = 1;\n// 没判空、没释放",
            "good": "int *p = malloc(sizeof(int));\nif (!p) return -1;\n*p = 1;\nfree(p);\np = NULL;",
            "note": "三步走：判空 → 使用 → 释放并置空。",
        },
    },
    49: {
        "say": "指针加 1 不是「地址加 1 个字节」，而是「挪一格」，一格有多大由它指向的类型决定。",
        "trap": "算 int* 的 p+1 时按 1 字节算，答案差得离谱——这是本知识点最常扣分的地方。",
        "mnemonic": "加几跨几格，一格一个 sizeof。",
        "demo": {
            "bad": "int a[3] = {1, 2, 3};\nint *p = a;\n// 以为 p+1 只比 p 大 1 字节",
            "good": "*(p + 2) == a[2];\n// 跨 2 个 int = 8 字节，值是 3",
            "note": "移位单位是「元素」，不是「字节」。",
        },
    },
    50: {
        "say": "char s[] 是「你自己的一个盒子，里面装着字符」；char *s 是「一张写着别人地址的纸条」。名字很像，能力差很多。",
        "trap": "该能改的地方用了 char *s（只读），或者该省地方的地方开了大数组。",
        "mnemonic": "带 [] 能改，带 * 别改字面串。",
        "demo": {
            "bad": "char *s = \"hi\";\ns[0] = 'H';\n// 运行崩溃",
            "good": "char s[] = \"hi\";\ns[0] = 'H';\n// 变成 \"Hi\"",
            "note": "要修改内容 → 数组；只是读 → 指针。",
        },
    },
    51: {
        "say": "输出字符串用 printf(\"%s\") 或 puts；输入整行用 fgets，读一个词用 scanf(\"%s\")。",
        "trap": "用 gets 读输入——它不限制长度，早就被标准弃用了；或者 %s 读长串越界。",
        "mnemonic": "整行读 fgets，遇空格停 %s。",
        "demo": {
            "bad": "char s[8];\ngets(s);\n// 不检长度，溢出",
            "good": "char s[8];\nfgets(s, sizeof(s), stdin);",
            "note": "fgets 会把长度上限一起带上，安全得多。",
        },
    },
    52: {
        "say": "C 已经备好一整套字符串工具：strlen 量长度、strcpy 复制、strcat 拼接、strcmp 比较、strstr 找子串。",
        "trap": "用 == 比较两个字符串——比的其实是地址，永远不相等，正确的做法是 strcmp。",
        "mnemonic": "长度 strlen，比较 strcmp。",
        "demo": {
            "bad": "if (s1 == s2)\n// 比的是地址",
            "good": "if (strcmp(s1, s2) == 0)\n// 内容相同",
            "note": "strcmp 返回 0 才表示两个字符串一样。",
        },
    },
    53: {
        "say": "把上面几件工具拼起来，就能做统计单词数、反转字符串、删除某字符这些真题里的活。",
        "trap": "遍历时写成 i <= strlen(s)，把末尾的 \\0 也当成有效字符处理了一遍。",
        "mnemonic": "遍历到 \\0 就停。",
        "demo": {
            "bad": "for (i = 0; i <= strlen(s); i++)\n// 多处理了一个 \\0",
            "good": "for (i = 0; s[i] != '\\0'; i++)\n// 只走真实字符",
            "note": "字符串长度不含 \\0，循环也要在它前面停。",
        },
    },
    # ---------- 第九章：结构体与共用体 ----------
    54: {
        "say": "结构体是「自己组装的一条记录」，把学号、姓名、分数这些不同类型的东西打包成一个整体。",
        "trap": "定义结构体时忘写最后那个分号，报错位置往往指到下一行，很难找。",
        "mnemonic": "先定义类型，再声明变量。",
        "demo": {
            "bad": "struct Stu { int id; }\n// 漏了分号",
            "good": "struct Stu { int id; char name[20]; };\nstruct Stu s1;",
            "note": "结构体的 } 后面一定要跟分号。",
        },
    },
    55: {
        "say": "结构体数组就是一张表：每一格是一条完整的记录，能按行号（下标）取到一个人。",
        "trap": "访问成员时忘了写下标，写成 s.id，编译器当然找不到。",
        "mnemonic": "数组名[下标] 点 成员。",
        "demo": {
            "bad": "struct Stu s[3];\ns.id = 1;\n// 缺下标",
            "good": "struct Stu s[3];\ns[0].id = 1;",
            "note": "先定位到第几条记录，再取字段。",
        },
    },
    56: {
        "say": "用指针访问结构体成员要用 ->，它只是 (*p).字段 的简写，少写括号用的。",
        "trap": "指针后面写了点号（p.id），编译不过；反过来变量后面写箭头，也一样错。",
        "mnemonic": "指针用 ->，变量用点。",
        "demo": {
            "bad": "struct Stu *p;\np.id = 1;\n// 应该是 ->",
            "good": "struct Stu *p = &s1;\np->id = 1;\n// 等价于 (*p).id = 1",
            "note": "看到 * 就用 ->，看到变量名就用点。",
        },
    },
    57: {
        "say": "共用体是所有成员「共用同一块内存」：写了这个，那个就被覆盖了。省地方，但不能同时保存。",
        "trap": "给 union 的一个成员赋值后，去读另一个成员，得到的是被覆盖后的乱值。",
        "mnemonic": "union 共用一块地，同时只留一个。",
        "demo": {
            "bad": "union U { int i; float f; } u;\nu.i = 1;\nu.f = 1.0;\n// u.i 已经被覆盖",
            "good": "u.f = 1.0;\nprintf(\"%f\", u.f);\n// 用哪个读哪个",
            "note": "union 里同一时刻只有一个成员是有效的。",
        },
    },
    58: {
        "say": "枚举是给「一组固定的取值」起好名字，比如星期一~星期日、红黄蓝，默认从 0 开始依次往后排。",
        "trap": "把枚举当字符串输出（printf(\"%s\", RED)），打出来是乱码或直接崩。",
        "mnemonic": "enum 默认从 0 数起。",
        "demo": {
            "bad": "enum Color { RED, GREEN };\nprintf(\"%s\", RED);\n// 枚举底层是整数",
            "good": "enum Color { RED, GREEN };\nprintf(\"%d\", RED);\n// 输出 0",
            "note": "枚举的好处是代码可读，本质仍是整数。",
        },
    },
    # ---------- 第十章：文件操作 ----------
    59: {
        "say": "用文件像开门进屋：fopen 开门，读写一番，用完 fclose 关灯走人——不关会一直占着。",
        "trap": "fopen 可能失败（文件不存在/没权限），不判 NULL 就直接读，程序崩在第一行。",
        "mnemonic": "打开要判空，用完要关闭。",
        "demo": {
            "bad": "FILE *fp = fopen(\"a.txt\", \"r\");\nfscanf(fp, \"%d\", &n);\n// 没判空",
            "good": "FILE *fp = fopen(\"a.txt\", \"r\");\nif (!fp) return -1;\n/* ...读写... */\nfclose(fp);",
            "note": "打开 → 判空 → 读写 → 关闭，四步一个不少。",
        },
    },
    60: {
        "say": "文件读写也分「按字符」和「按行」：fgetc/fputc 一次一字符，fgets/fputs 一次一行，按需要挑。",
        "trap": "用 while (!feof(fp)) 当循环条件，文件读完还会多做一轮，把上一条数据重复处理。",
        "mnemonic": "按需选字符或行，判断看返回值。",
        "demo": {
            "bad": "while (!feof(fp)) {\n    fgets(buf, sizeof(buf), fp);\n    puts(buf);\n}\n// 最后一条会重复",
            "good": "while (fgets(buf, sizeof(buf), fp)) {\n    puts(buf);\n}",
            "note": "直接用读取函数的返回值做条件，最稳。",
        },
    },
    61: {
        "say": "fprintf/fscanf 就是「带文件的 printf/scanf」，格式符的规则和键盘屏幕那套一模一样。",
        "trap": "fscanf 读字符串没写长度上限，读到超长内容照样溢出。",
        "mnemonic": "格式符，照搬 printf。",
        "demo": {
            "bad": "fscanf(fp, \"%s\", buf);\n// 不限长度",
            "good": "fscanf(fp, \"%99s\", buf);\n// 限 99 字符",
            "note": "读之前先想清楚：目标缓冲区有多大。",
        },
    },
    62: {
        "say": "文件里有个看不见的「光标」，fseek 能把它挪到任意位置，于是可以直接跳到第 3 条记录去读。",
        "trap": "fseek 的偏移量要按字节算，想跳第 3 条记录却只写了 3，跳错地方读到半条记录。",
        "mnemonic": "偏移量 = 序号 × sizeof。",
        "demo": {
            "bad": "fseek(fp, 3, SEEK_SET);\n// 只挪了 3 个字节",
            "good": "fseek(fp, 3L * sizeof(struct Stu), SEEK_SET);\n// 跳到第 4 条记录开头",
            "note": "偏移量的单位是字节，不是记录条数。",
        },
    },
    # ---------- 第十一章：预处理与高级特性 ----------
    63: {
        "say": "宏是「编译前的文本替换」：编译器还没开始干活，宏就已经被原地换掉了。带参数的宏，每个参数都要加括号。",
        "trap": "带参宏不加括号：SQ(1+2) 展开成 1+2*1+2，算出来是 5，看着完全不像错。",
        "mnemonic": "宏是替换，参数都加括号。",
        "demo": {
            "bad": "#define SQ(x) x * x\nSQ(1 + 2)   /* 1+2*1+2 = 5 */",
            "good": "#define SQ(x) ((x) * (x))\nSQ(1 + 2)   /* 9 */",
            "note": "每个参数加括号，整个表达式再加一层。",
        },
    },
    64: {
        "say": "条件编译是「按条件决定这段代码要不要参与编译」，最常用的是调试开关：要调试就打开，发布就关掉。",
        "trap": "#ifdef 是「有没有定义过」，#if 是「值是不是真」，两者混用会得出相反的结果。",
        "mnemonic": "#ifdef 看有没有定义。",
        "demo": {
            "bad": "#ifdef DEBUG = 1\n// 用法不对，判的是「有没有定义」",
            "good": "#ifdef DEBUG\n    printf(\"调试信息\\n\");\n#endif",
            "note": "用 -DDEBUG 编译就打开，不加就自动消失。",
        },
    },
    65: {
        "say": "typedef 是给类型起个外号（比如 PINT 代表 int*），是编译器认的；位域是让一个整数里的每一位都被用上，省空间。",
        "trap": "把 typedef 当 #define 用：宏是文本替换，typedef 是类型别名，声明多个变量时结果完全不同。",
        "mnemonic": "typedef 起外号，位域省空间。",
        "demo": {
            "bad": "#define PINT int*\nPINT a, b;\n// 只有 a 是指针，b 是 int",
            "good": "typedef int *PINT;\nPINT a, b;\n// a、b 都是指针",
            "note": "要「成批都是一样的类型」，就用 typedef。",
        },
    },
    # === KITS-APPEND-MARKER ===
}


def get_kit(kp_id: int) -> Optional[dict]:
    """取该知识点的预置补丁内容；未预置返回 None。"""
    try:
        return KITS.get(int(kp_id))
    except (TypeError, ValueError):
        return None


def _kp_pool(kp_id: int) -> List[dict]:
    """该知识点在题库里的全部题目（真实数据）。"""
    from utils.question_bank import QUESTIONS
    kp_id = int(kp_id)
    return [q for q in QUESTIONS if int(q["kp_id"]) == kp_id]


_DIFF_RANK = {"入门": 0, "进阶": 1, "挑战": 2}


def _pick_exam(pool: List[dict], exclude_ids: Optional[set] = None) -> Optional[dict]:
    """从真实题目里挑一道当「考场长这样」。

    挑选优先级：带解析 → 从入门档起步 → 题干短（扫一眼能读完）。
    参数 exclude_ids 用来避开下方「现在就练」已经列出的题，免得同一道题
    在卡片里出现两遍（真题展示与动手练习各司其职）。

    只做挑选，不做改写——展示的一定是题库原文，可逐字核对。
    """
    if not pool:
        return None
    cand = list(pool)
    if exclude_ids:
        rest = [q for q in cand if q.get("id") not in exclude_ids]
        if rest:                       # 全部被排除时宁可重复，也不能留空
            cand = rest
    cand = sorted(cand, key=lambda q: (
        0 if (q.get("analysis") or "").strip() else 1,
        _DIFF_RANK.get(q.get("difficulty"), 9),
        len(q.get("stem") or ""),
        q.get("id") or "",
    ))
    q = cand[0]
    return {
        "question_id": q.get("id"),
        "stem": (q.get("stem") or "").strip(),
        "options": q.get("options") or None,
        "analysis": (q.get("analysis") or "").strip(),
        "difficulty": q.get("difficulty"),
    }


def _derive(kp_id: int, pool: List[dict]) -> dict:
    """未预置口诀时的派生兜底：仍然给具体内容，不给空话。

    兜底也不编造：人话槽位改为「先照抄真题改一遍」的动作指引，
    口诀槽位直接采用题目自带的 error_pattern（真实错因标签）。
    """
    exam = _pick_exam(pool) or {}
    err = ""
    for q in pool:
        if (q.get("error_pattern") or "").strip():
            err = q["error_pattern"].strip()
            break
    return {
        "say": "这个知识点没有预设口诀，最快的办法是：把下面这道真题照抄一遍，"
               "再把其中一行改掉，看看结果怎么变。",
        "trap": err or "先看清题干问的是「值」还是「地址」，这是本知识点最常见的栽跟头处。",
        "mnemonic": err or "先照抄，再改动，看变化。",
        "demo": {
            "bad": "（照抄真题的写法，先跑一遍）",
            "good": (exam.get("analysis") or "（对照解析，把关键那一行单独抄出来）"),
            "note": "抄 + 改 + 看结果，是记住这个点最快的方式。",
        },
        "source": "derived",
    }


def build_kit(kp_id: int, pool: Optional[List[dict]] = None,
              exclude_ids: Optional[set] = None) -> dict:
    """组装完整补丁卡：预置口诀 + 题库真题 + 来源标注。

    参数
    ----
    kp_id       : 知识点 id
    pool        : 该知识点的题目列表；不传则自行从题库取（避免重复扫描时可外部传入）
    exclude_ids : 需要避开的题目 raw id 集合（通常是下方「现在就练」已列出的题）

    返回
    ----
    {"say","trap","mnemonic","demo","exam","source"}
    exam 为 None 表示题库存量里暂无该知识点的题（前端应如实标注，不编题）。
    """
    if pool is None:
        pool = _kp_pool(kp_id)

    base = get_kit(kp_id)
    if base is None:
        kit = _derive(kp_id, pool)
    else:
        kit = {
            "say": base.get("say", ""),
            "trap": base.get("trap", ""),
            "mnemonic": base.get("mnemonic", ""),
            "demo": base.get("demo") or {},
            "source": "curated",
        }
    kit["exam"] = _pick_exam(pool, exclude_ids)
    kit.setdefault("source", "curated")
    return kit


if __name__ == "__main__":
    # 自检：覆盖度 + 每张卡是否都拿到了真题
    from utils.question_bank import QUESTIONS
    kp_ids = sorted({int(q["kp_id"]) for q in QUESTIONS})
    print(f"题库覆盖知识点 {len(kp_ids)} 个；已预置口诀 {len(KITS)} 个")

    missing = [k for k in kp_ids if k not in KITS]
    print(f"未预置（走派生兜底）：{missing or '无'}")

    no_exam = []
    for k in kp_ids:
        if build_kit(k)["exam"] is None:
            no_exam.append(k)
    print(f"拿不到真题的 KP：{no_exam or '无'}")

    print(f"口诀偏长（>20 字，影响背诵）的 KP："
          f"{[k for k, v in KITS.items() if len(v.get('mnemonic', '')) > 20] or '无'}")
    for k in (13, 49, 48):
        kit = build_kit(k)
        print(f"\nKP{k} 补丁卡：")
        print(f"  人话：{kit['say']}")
        print(f"  陷阱：{kit['trap']}")
        print(f"  口诀：{kit['mnemonic']}")
        print(f"  对照：❌ {kit['demo'].get('bad', '').splitlines()[0]}")
        print(f"        ✅ {kit['demo'].get('good', '').splitlines()[0]}")
        if kit["exam"]:
            print(f"  真题：Q{kit['exam']['question_id']} "
                  f"{kit['exam']['stem'].splitlines()[0][:40]}")
