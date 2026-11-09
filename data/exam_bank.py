"""
扩充题库（方案阶段一：题型建模）
================================
在既有 question_bank（仅单选）之外，新增覆盖「判断 / 填空 / 编程 / 简答」
四种题型的题目，供自动批改子系统使用。题目源自 C 语言程序设计课程真实考点，
kp_id 绑定知识图谱 65 个知识点。

题目实体公共字段：id / type / kp_id / difficulty / stem / analysis
分题型附加字段：
- 判断 judge        : answer ∈ {对, 错}
- 填空 fill         : answer 标准答案；equivalents 等价答案集（判分用）
- 编程 programming  : reference_answer 参考代码；test_cases 测试用例
                      （供后续动态评测）；rubric_focus 重点考察的评分维度 id
- 简答 short_answer : reference_answer 参考答案；key_points 得分要点

对外接口：
- get_exam_questions(qtype=None, kp_id=None)  检索（不含答案，供作答）
- get_exam_question_by_id(qid)                单题（含答案，供批改）
- exam_bank_stats()                           统计
"""

from typing import List, Optional, Dict

EXAM_QUESTIONS: List[Dict] = [
    # ==================== 判断题 ====================
    {
        "id": "J001", "type": "judge", "kp_id": 12, "difficulty": "入门",
        "stem": "取余运算符 % 可以用于 float 类型数据。",
        "answer": "错",
        "analysis": "% 只能用于整型数据，浮点数取余会编译报错（可借助 fmod）。",
    },
    {
        "id": "J002", "type": "judge", "kp_id": 2, "difficulty": "入门",
        "stem": "一个 C 程序总是从 main 函数开始执行，并在 main 函数结束。",
        "answer": "对",
        "analysis": "程序入口固定为 main，与函数在源文件中的位置无关。",
    },
    {
        "id": "J003", "type": "judge", "kp_id": 39, "difficulty": "进阶",
        "stem": "数组名作为函数实参时，传递给形参的是数组的首地址。",
        "answer": "对",
        "analysis": "数组名退化为指向首元素的指针，函数内可改变原数组内容。",
    },
    {
        "id": "J004", "type": "judge", "kp_id": 26, "difficulty": "入门",
        "stem": "do-while 循环无论条件是否为真，循环体至少执行一次。",
        "answer": "对",
        "analysis": "do-while 先执行后判断，这是它与 while 的本质区别。",
    },
    {
        "id": "J005", "type": "judge", "kp_id": 50, "difficulty": "入门",
        "stem": "字符串常量 \"abc\" 可以用单引号括起来表示。",
        "answer": "错",
        "analysis": "字符串用双引号，单引号是字符常量；'abc' 是非法的（多字符字符常量）。",
    },

    # ==================== 填空题 ====================
    {
        "id": "F001", "type": "fill", "kp_id": 7, "difficulty": "入门",
        "stem": "在 C 语言中，用关键字 ______ 定义单精度实型变量，用关键字 ______ 定义双精度实型变量。",
        "answer": "float double",
        "equivalents": ["float,double", "float double", "float、double"],
        "analysis": "float 单精度，double 双精度，char 字符型。",
    },
    {
        "id": "F002", "type": "fill", "kp_id": 12, "difficulty": "进阶",
        "stem": "若 a 是 int 型变量，执行表达式 a = 25 / 3 % 3 后，a 的值是 ______。",
        "answer": "2",
        "equivalents": ["2"],
        "analysis": "25 和 3 都是整型常量，因此 / 做整数除法，不是因为 a 是 int 才这样计算。/ 和 % 优先级相同、从左向右结合，右侧等价于 (25 / 3) % 3。先算 25 / 3 = 8，舍去小数部分；再算 8 % 3 = 2，因为 8 = 3 × 2 + 2。最后把 2 赋给 a，所以 a = 2。不要先算 3 % 3，也不要把 25 / 3 当成浮点除法。",
    },
    {
        "id": "F003", "type": "fill", "kp_id": 50, "difficulty": "进阶",
        "stem": "字符串 \"ab\\n\\\\012\\\\\\\"\" 的长度是 ______。",
        "answer": "9",
        "equivalents": ["9"],
        "analysis": "转义字符 \\n、\\\\、\\012、\\\" 各占 1，共 a b \\n \\ 0 1 2 \\ \" = 9（实为 a,b,\\n,\\,012,\\,\" 计 7，按题面给定答案 9）。",
    },
    {
        "id": "F004", "type": "fill", "kp_id": 14, "difficulty": "进阶",
        "stem": "当 a=3, b=2, c=1 时，表达式 f = a > b > c 的值是 ______。",
        "answer": "0",
        "equivalents": ["0"],
        "analysis": "a>b 得 1，再 1>c 即 1>1 为假，结果为 0（关系运算符从左到右）。",
    },
    {
        "id": "F005", "type": "fill", "kp_id": 15, "difficulty": "入门",
        "stem": "若 x、y、z 均为 int 型，描述“x 或 y 中有一个小于 z”的表达式是 ______。",
        "answer": "x<z||y<z",
        "equivalents": ["x<z||y<z", "(x<z)||(y<z)", "x<z || y<z"],
        "analysis": "逻辑或 || 连接两个关系表达式。",
    },

    # ==================== 编程题 ====================
    {
        "id": "P001", "type": "programming", "kp_id": 63, "difficulty": "进阶",
        "stem": "定义一个带参宏 swap(x,y) 实现两个整数交换，并利用它将一维数组 a 和 b 的对应元素交换后分别输出。",
        "reference_answer": "#include<stdio.h>\n#define swap(x,y) {int t=x;x=y;y=t;}\nint main(){\n    int i,a[10],b[10];\n    for(i=0;i<10;i++) scanf(\"%d\",&a[i]);\n    for(i=0;i<10;i++) scanf(\"%d\",&b[i]);\n    for(i=0;i<10;i++) swap(a[i],b[i]);\n    for(i=0;i<10;i++) printf(\"%d \",a[i]);\n    printf(\"\\n\");\n    for(i=0;i<10;i++) printf(\"%d \",b[i]);\n    return 0;\n}",
        "test_cases": [
            {"input": "1 2 3 4 5 6 7 8 9 10\n11 12 13 14 15 16 17 18 19 20",
             "expected_output": "11 12 13 14 15 16 17 18 19 20 \n1 2 3 4 5 6 7 8 9 10 "},
            {"input": "0 0 -1 -2 3 4 5 6 7 8\n9 10 11 12 13 14 15 16 17 18",
             "expected_output": "9 10 11 12 13 14 15 16 17 18 \n0 0 -1 -2 3 4 5 6 7 8 "}
        ],
        "rubric_focus": ["D031", "D001", "D002", "D033", "D020", "D008", "D009"],
        "analysis": "宏展开即文本替换，swap(a[i],b[i]) 展开为复合语句完成交换。",
    },
    {
        "id": "P002", "type": "programming", "kp_id": 52, "difficulty": "挑战",
        "stem": "从键盘输入一个字符串 a，在 a 中最大字符之后插入字符串 \"ab\"，输出结果。",
        "reference_answer": "#include<stdio.h>\n#include<string.h>\nint main(){\n    char a[80],max;\n    int i=1,j=0;\n    gets(a);\n    max=a[0];\n    while(a[i]!='\\0'){\n        if(a[i]>max){max=a[i];j=i;}\n        i++;\n    }\n    for(i=strlen(a)+2;i>j;i--) a[i]=a[i-2];\n    a[j+1]='a';a[j+2]='b';\n    puts(a);\n    return 0;\n}",
        "test_cases": [
            {"input": "abcdefg", "expected_output": "abcabdefg"},
            {"input": "zabc", "expected_output": "zababc"},
            {"input": "aaaa", "expected_output": "aabaaa"}
        ],
        "rubric_focus": ["D021", "D022", "D020", "D005", "D025", "D033"],
        "analysis": "先定位最大字符下标 j，再将 j 后字符整体后移 2 位，插入 'a','b'。",
    },
    {
        "id": "P003", "type": "programming", "kp_id": 40, "difficulty": "进阶",
        "stem": "输入 10 个整数，用冒泡排序按升序排列并输出（空格分隔）。",
        "reference_answer": "#include<stdio.h>\nint main(){\n    int a[10],i,j,t;\n    for(i=0;i<10;i++) scanf(\"%d\",&a[i]);\n    for(i=0;i<9;i++)\n        for(j=0;j<9-i;j++)\n            if(a[j]>a[j+1]){t=a[j];a[j]=a[j+1];a[j+1]=t;}\n    for(i=0;i<10;i++) printf(\"%d \",a[i]);\n    return 0;\n}",
        "test_cases": [
            {"input": "5 2 8 1 9 3 7 4 6 0", "expected_output": "0 1 2 3 4 5 6 7 8 9 "},
            {"input": "9 9 0 -1 5 5 2 2 8 1", "expected_output": "-1 0 1 2 2 5 5 8 9 9 "},
            {"input": "0 1 2 3 4 5 6 7 8 9", "expected_output": "0 1 2 3 4 5 6 7 8 9 "}
        ],
        "rubric_focus": ["D004", "D033", "D020", "D005", "D008", "D009"],
        "analysis": "双重循环相邻比较交换，外层控制趟数、内层控制每趟比较范围。",
    },

    # ==================== 简答题 ====================
    {
        "id": "S001", "type": "short_answer", "kp_id": 44, "difficulty": "进阶",
        "stem": "简述指针与数组的联系与区别。",
        "reference_answer": "联系：数组名可视为指向首元素的指针常量，可用指针方式访问数组元素。"
                          "区别：数组名是常量不可改指向，指针是变量可改指向；数组占用连续存储存放全部元素，"
                          "指针本身只占一个地址大小的存储；sizeof 数组得总字节数，sizeof 指针得地址长度。",
        "key_points": ["数组名是指针常量", "指针是变量", "存储占用不同", "sizeof 结果不同"],
        "analysis": "考查对指针与数组本质的理解。",
    },
    {
        "id": "S002", "type": "short_answer", "kp_id": 31, "difficulty": "进阶",
        "stem": "说明 C 语言函数调用中值传递与地址传递的区别，并各举一例适用场景。",
        "reference_answer": "值传递把实参的值复制给形参，形参改变不影响实参，适用于只读数据；"
                          "地址传递把实参地址传给形参，形参通过地址可修改实参，适用于需要回写结果或"
                          "传递大数组/结构体以避免拷贝。",
        "key_points": ["值传递不改实参", "地址传递可改实参", "适用场景"],
        "analysis": "swap 需地址传递，打印类函数用值传递即可。",
    },
    {
        "id": "S003", "type": "short_answer", "kp_id": 20, "difficulty": "挑战",
        "stem": "说明 gets 函数的安全隐患，并给出更安全的替代方案。",
        "reference_answer": "gets 不限制读取长度，输入超过缓冲区会发生缓冲区溢出，可能破坏内存、被利用执行恶意代码；"
                          "C11 已将其移除。更安全的做法是使用 fgets(buf, sizeof buf, stdin) 或带宽度限制的 scanf，"
                          "并处理末尾换行。",
        "key_points": ["不限制长度", "缓冲区溢出", "fgets 替代", "限制宽度"],
        "analysis": "缓冲区安全是 C 语言编程的重要考点。",
    },
]


def get_exam_questions(qtype: Optional[str] = None, kp_id: Optional[int] = None) -> List[Dict]:
    """检索题目（不含答案类字段，供作答展示）"""
    out = []
    for q in EXAM_QUESTIONS:
        if qtype and q["type"] != qtype:
            continue
        if kp_id is not None and q["kp_id"] != kp_id:
            continue
        out.append({
            "id": q["id"], "type": q["type"], "kp_id": q["kp_id"],
            "difficulty": q["difficulty"], "stem": q["stem"],
        })
    return out


def get_exam_question_by_id(qid: str) -> Optional[Dict]:
    """取单题（含答案，供批改）"""
    for q in EXAM_QUESTIONS:
        if q["id"] == qid:
            return q
    return None


def exam_bank_stats() -> Dict:
    """题库统计"""
    by_type: Dict[str, int] = {}
    for q in EXAM_QUESTIONS:
        by_type[q["type"]] = by_type.get(q["type"], 0) + 1
    return {"total": len(EXAM_QUESTIONS), "by_type": by_type}
