# 手机阅读测试

用注意力机制示例试读，不调用模型。

## 1. 注意力公式

**缩放点积注意力**用查询和键计算权重。键向量的维度为 $d_k$。

$$
A = \frac{QK^\top}{\sqrt{d_k}}
$$

$$
Y = \mathrm{softmax}(A)V
$$

## 2. Python 代码

```python
import torch


def attention(q, k, v):
    # 先计算分数，再对每行归一化
    scale = q.size(-1) ** 0.5
    scores = q @ k.mT / scale
    weights = scores.softmax(-1)
    return weights @ v
```

## 3. 模型对比

| 结构 | 例子 | 注意力 | 常见用途 |
|---|---|---|---|
| Encoder | BERT | 双向 | 文本分类 |
| Decoder | GPT | 因果掩码 | 文本续写 |
| Encoder-Decoder | T5 | 自注意力与交叉注意力 | 翻译与摘要 |


## 4. 矩阵与多行公式

假设两个词的注意力权重如下，每一行的权重之和都是 1。

$$
W = \begin{bmatrix}
0.8 & 0.2 \\
0.3 & 0.7
\end{bmatrix}
$$

对应的输出是两个值向量的加权和。

$$
\begin{aligned}
y_1 &= 0.8v_1 + 0.2v_2 \\
y_2 &= 0.3v_1 + 0.7v_2
\end{aligned}
$$
