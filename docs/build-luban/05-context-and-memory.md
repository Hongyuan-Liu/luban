# 第 5 章　让它了解项目，记住你

## 一、它怎么又忘了

假设你让 Luban 给项目加一个测试。它很快写好了，代码也不错，只是用了 unittest。你告诉它：我们项目用 pytest。它道歉，改好，一切顺利。

第二天，你打开一个新会话，让它再加一个测试。它又用了 unittest。

这时候你大概会有点恼火。你并没有要求它多聪明，只是希望它像一个正常的同事：进了项目，先看看这里的规矩；我说过的话，别让我说第二遍。

这就是我们这一章要满足的需求，一共两件事：**了解项目，记住偏好。**

听起来不难。把项目规矩写进一个文件，把偏好写进另一个文件，每次调用模型之前读出来，拼到系统提示词里，不就行了？几行代码的事：

```python
# 示意代码：最直接的做法
def build_system_prompt():
    rules = Path("LUBAN.md").read_text()
    memory = Path("MEMORY.md").read_text()
    return BASE_PROMPT + rules + memory
```

这段代码真的能用，功能上一点毛病都没有。但如果就这样上线，你的 Agent 会变得又慢又贵，而且不会有任何报错告诉你原因。

问题出在哪？

## 二、藏在账单里的问题

要看清这个问题，得先知道模型是怎么“记住”一段对话的。

答案是，它根本不记。模型的接口没有记忆，每调用一次，我们都要把系统提示词和完整的对话历史从头发一遍。Agent 干一个活，往往要反复调用模型：读个文件，调一次；改行代码，再调一次。一个任务调用二十次，开头那些内容就要重复发送二十次。

这太浪费了，所以模型厂商提供了一种优化，叫**提示词缓存**，也就是 Prompt Cache。如果这次请求的开头和上次一样，这部分就不用重新计算，速度更快，价格也便宜很多。

关键在于“开头一样”这四个字。缓存是从第一个字开始往后比的，一旦遇到不同，从那里往后就全部作废，哪怕后面的内容一模一样。

```mermaid
flowchart LR
    subgraph A["系统提示词没变：前面全部命中"]
        direction LR
        A1["系统提示词 ✅"] --> A2["对话历史 ✅"] --> A3["新消息"]
    end
    subgraph B["系统提示词改了一个字：后面全部作废"]
        direction LR
        B1["系统提示词 ❌"] --> B2["对话历史 ❌"] --> B3["新消息"]
    end
    A ~~~ B
```

现在回头看刚才那段代码。系统提示词排在对话历史的前面，而我们偏偏把会变的记忆放了进去。模型每记住一件新事，系统提示词就变一次，后面积累的整段对话历史也就跟着重算一遍。对话越长，代价越大。

于是矛盾出现了：**想让它知道新东西，就得改提示词；想让它又快又便宜，提示词就不能动。**

这一章后面所有的设计，都是在化解这个矛盾。

## 三、先拆需求，再想办法

面对一个矛盾，先别急着找技术方案。我们把“了解项目，记住偏好”这句话拆开，看看里面到底有几个问题。

第一个问题，**项目规矩从哪来？** 这些规矩由人来写，放在项目目录里。Luban 只负责找到它、读懂它。

第二个问题，**偏好由谁来记？** 不能指望用户自己去编辑文件，得让模型在聊天中自己判断什么值得记，然后动手写下来。

第三个问题，**怎么送到模型面前？** 这就是刚才的矛盾，也是最难的一个。

第四个问题，**模型忘了记怎么办？** 它一心扑在任务上，很容易干完活就走，什么也没留下。

问题清楚了，再来定验收标准。怎样才算做好？同一个会话里，不管调用多少次模型，这些内容在系统提示词里必须一字不差；这个会话里记下的事，下个会话要能看到；记忆不能无限膨胀；还有，项目文件可能来自别人的仓库，不能让里面的恶意指令轻易混进来。

有了这四条标准，我们就能判断一个方案到底行不行了。

## 四、关键的一问

先解决最难的第三个问题：怎么送到模型面前。我们有三条路。

第一条，就是开头那样，每次都读最新的文件。信息永远新鲜，但缓存保不住，直接违反第一条标准。

第二条，不动系统提示词，把项目规矩当成一条普通消息，加到对话末尾。缓存保住了，可是对话变长以后，旧消息会被压缩成摘要，项目规矩也可能跟着走样。这种东西，应该待在一个稳固的位置。

第三条，会话开始时读一次，然后**冻结**。整个会话都用这一份，文件后来怎么变都不管。缓存和稳定性都有了，代价是中途的更新，这个会话看不到。

第三条看起来最好，但这个代价能接受吗？刚记住的事情，居然要到下个会话才生效，听起来很奇怪。

所以我们要问一个关键的问题：刚记住的事，真的需要马上放进系统提示词吗？

想想 pytest 那个例子。你说“我们用 pytest”，这句话此刻就在对话里，模型看得见。当前会话根本不缺这条信息，真正缺它的，是明天那个一片空白的新会话。

想通这一点，矛盾就化解了。**对话管当下，记忆管以后。** 记忆立刻写进磁盘，但等到下个会话再进提示词，而我们几乎没有损失什么。

这就是 Luban 的选择：首轮冻结。

接下来你可能会问，DeepAgents 不是自带记忆功能吗，为什么不直接用？其实它自带的记忆中间件，也是首轮读取，之后不再重读，读的这一半和我们想的一样。差别在写的那一半：它让模型用普通的文件编辑工具去改记忆文件，没有字数限制，写入前也没有专门的安全检查。所以 Luban 保留了读的思路，把写的部分换成了自己的。

最后还有一个选择：记忆要不要用向量数据库？Luban 没有用，它只维护两个很短的文件。一个记项目的事，上限两千二百个字符；一个记用户的偏好，上限一千三百多个字符。

为什么这么小气？因为这些内容每次请求都要带上，短，才带得起。而且有了上限，模型就必须取舍，写不下了就得合并旧的、删掉没用的。至于那些没能留下的细节，可以去搜第 4 章讲过的会话归档。

## 五、从方案到模块

方案有了，是不是可以写代码了？还不行。现在动手，很容易把所有逻辑堆进一个文件：读规则、写记忆、拼提示词、做检查，全搅在一起。我们先想清楚要分成几块，每块放在哪里。

### 第一步：看看谁会用到记忆

还是从那三个老问题开始。第一个：谁会用到它？

拿记忆来说。模型要用，它在聊天中把偏好记下来。系统提示词要用，新会话开始时得把记忆读出来。用户也要用，他可能在终端里输入一条斜杠命令，自己加一条记忆，或者打开网页，在界面上修改。

一数，有四个地方。如果把“写记忆”的逻辑放进模型的工具里，斜杠命令和网页就得各抄一份。字数检查抄三遍，加锁也抄三遍，哪天漏改一处，就是一个缺陷。

所以，记忆的读写规则必须独立出来，不偏向任何一个使用者，让四个地方都来用它。这就是第一个模块：**记忆存储**。它是纯粹的业务逻辑，代码里看不到 LangChain 的影子。

### 第二步：看看由谁来触发

有了存储，接下来考虑怎么把它接到 Agent 上。框架给了我们两种接入方式：工具和中间件。该用哪一种？只要问一句：这件事由谁决定做不做？

“要不要记下这句话”，得由模型根据对话来判断，所以它应该是一个**工具**，模型想用就调。

“新会话要把记忆读出来”，这件事每次都必须发生，不能看模型的心情，所以它应该是**中间件**，由框架自动执行。项目规矩也一样，必须每次都读。提醒模型记东西，当然更不能靠模型自觉，也是中间件。

### 第三步：看看最后由谁组装

现在模块都有了，还缺一个地方把它们接起来。这就是第 1 章的装配工厂，它创建记忆存储，再把存储分别交给工具和中间件。

这样一来，整个结构就清楚了，一共三层：

```mermaid
flowchart TD
    F["装配层：工厂函数<br/>创建各模块，把它们接起来"]
    subgraph I["接入层：把业务能力接到 Agent 上"]
        T["记忆工具<br/>模型决定何时调用"]
        M1["记忆中间件"]
        M2["项目上下文中间件"]
        M3["学习提醒中间件"]
    end
    subgraph D["领域层：业务规则，不依赖框架"]
        S["记忆存储"]
        TS["威胁扫描器"]
    end
    X["斜杠命令、网页"]
    F --> I
    T --> S
    M1 --> S
    X --> S
    M2 --> TS
    S --> TS
```

最下面是领域层，管业务规则。中间是接入层，把这些规则接到 Agent 上。最上面是装配层，负责组装。箭头绝不往上指，下面的模块不知道上面有谁。所以将来就算换掉框架，记忆存储也一行都不用改。

对应到项目里，就是这几个文件：

```text
luban/
├── memory/store.py               领域层：记忆存储
├── security/threat_scanner.py    领域层：威胁扫描器
├── tools/memory_tool.py          接入层：记忆工具
├── middleware/memory.py          接入层：记忆中间件
├── middleware/context.py         接入层：项目上下文中间件
├── middleware/learning_nudge.py  接入层：学习提醒中间件
└── agent/factory.py              装配层：工厂函数
```

对照一下第 0 章的蓝图，这三层正好是其中的三层。三个问题一问，代码该放在哪里，也就清楚了。

## 六、详细设计：要写哪些类和函数

在动手之前，先把第三节的四条验收标准，加上“模型忘了记怎么办”这个问题，一条条落到类和函数上。

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 同一会话提示词一字不差 | 两个读取中间件的 `before_agent()` | 会话状态 → 冻结的内容 |
| 这次记下，下次能看到 | `CuratedMemoryStore.add / replace / remove` 写，`LubanMemoryMiddleware` 读 | 内容 → `MemoryResult` |
| 记忆不能无限膨胀 | `CuratedMemoryStore` 的上限检查 | 内容 → 写入，或拒绝 |
| 恶意指令不轻易混进来 | `ThreatScanner.scan()` | 一段文字 → 可疑之处 |
| 提醒模型记东西 | `LearningNudgeMiddleware` | 模型的回复 → 要不要提醒 |

```mermaid
classDiagram
    class CuratedMemoryStore {
        -_entries
        -_limits
        -_last_hashes
        -_turn_failures
        +add(target, content) MemoryResult
        +replace(target, old_text, content) MemoryResult
        +remove(target, old_text) MemoryResult
        +read_entries(target)
        +load_from_disk()
        -_sync_and_check_drift_locked(target)
        -_resolve_match_index(entries, old_text)
        -_commit_locked(target, entries, message)
    }
    class MemoryResult {
        +success
        +entries
        +char_count
        +error
    }
    class ThreatScanner {
        +scan(text, scope)
        +first_threat_message(text, scope)
    }
    class LubanMemoryMiddleware {
        +before_agent(state)
        +wrap_model_call(request, handler)
    }
    class LubanContextMiddleware {
        +before_agent(state)
        +wrap_model_call(request, handler)
        -_load_file_section(path, label)
    }
    class LearningNudgeMiddleware {
        +wrap_model_call(request, handler)
        +after_model(state)
    }
    CuratedMemoryStore ..> MemoryResult
    CuratedMemoryStore --> ThreatScanner
    LubanContextMiddleware --> ThreatScanner
    LubanMemoryMiddleware --> CuratedMemoryStore
```

### 类一：CuratedMemoryStore 的实现要求

1. 任何写操作，都要在文件锁里完成。
2. 写之前，必须确认文件没有被别人动过；动过就拒绝，并且先备份。
3. 内容要通过安全扫描，不能为空，不能带分隔符。
4. 超出上限就拒绝，并告诉对方该怎么办。
5. 用原文片段定位条目，找到且只找到一条才算数。
6. 落盘要原子写入，落完再更新内存和指纹。
7. 一轮里失败三次，就不再接受写入。
8. 不抛异常，一律返回结果对象。

### 类二和类三：两个读取中间件的实现要求

1. 会话状态里已经有了，就什么都不做。
2. 没有，才去读，读到的放进会话状态，字段标成私有。
3. 每次调用模型时，把它加到提示词末尾，只改这次请求。
4. 什么都没读到，也要记下来，否则下一轮又会去读一次。
5. 项目规矩来自外面，必须先扫描再截断；有问题就整份拦下，但不能让程序出错。

第四条很容易被忽略。没读到东西，返回一个空的字符串，而不是空值。判断“冻结过没有”的时候，看的是它“是不是空值”，而不是“有没有内容”。差一个字，意思完全不同。

### 类四：LearningNudgeMiddleware 的实现要求

1. 用三个字段记住状态：聊了几轮，用了几次工具，有没有提醒等着发。
2. 模型主动记了东西，全部清零。
3. 还在用工具，说明这一轮没完，只数工具，不数轮次。
4. 没用工具，说明一轮结束了，轮次加一，再看条件够不够。
5. 提醒发过一次，就要取消，不能重复。

## 七、逐个模块，从设计到实现

模块划好了，我们从最底层开始，一个一个做。对每个模块，都先想清楚它该长什么样，再看代码。

### 模块一：记忆存储

**它要对外提供什么？**

先不想内部怎么实现，只想别人会怎么用它。需要读，也需要写。读很简单，难的是写。

最省事的设计，是只提供一个“写入全部内容”的方法。但调用它的是模型，模型如果漏抄了几条，旧记忆就丢了。所以我们把写拆成三个小动作：加一条、改一条、删一条，每次只动一条，出错也伤不到其他记忆。

改和删的时候，怎么指明是哪一条？用编号吗？模型在系统提示词里看到的是一段段文字，没有编号。那就让它直接引用原文里的一小段，能唯一匹配上就行，匹配到多条就拒绝，请它说得更具体。

写失败了怎么通知调用者？抛异常吗？前面说过有四个地方要用它，它们对失败的处理都不一样：工具要告诉模型，命令要显示给用户，网页要返回错误码。所以不抛异常，而是统一返回一个结果对象，里面写明成功与否、失败的原因、现在用了多少字，怎么呈现由调用者决定。

这样，接口就定下来了：

```python
# luban/memory/store.py：对外接口（省略实现）
class CuratedMemoryStore:
    def load_from_disk(self) -> None: ...
    def read_entries(self, target) -> list[str]: ...
    def add(self, target, content) -> MemoryResult: ...
    def replace(self, target, old_text, content) -> MemoryResult: ...
    def remove(self, target, old_text) -> MemoryResult: ...
    def reset_turn_failures(self) -> None: ...
```

参数里的 target，用来选择写项目记忆还是用户偏好。最后那个重置方法，我们马上就会讲到。

**它内部要记住什么？**

接口有了，再看内部。一个对象要保存哪些数据，取决于它要应付哪些麻烦：

```python
# luban/memory/store.py，__init__（节选）
self._limits = {"memory": memory_char_limit, "user": user_char_limit}
self._entries = {"memory": [], "user": []}
self._last_hashes = {"memory": None, "user": None}
self._turn_failures = 0
self._thread_lock = threading.RLock()
```

这里的每个字段，背后都是一个具体的麻烦。

字数上限，防止记忆无限膨胀。条目列表，存的是当前的记忆。哈希值，是文件内容的指纹：你可能会用编辑器手动整理记忆文件，程序如果不知道，一写就把你的修改盖掉了。记下指纹，写之前比一比，就能发现文件被动过。

失败次数，用来对付固执的模型。它可能反复写一条超长的记忆，一直失败一直试，所以同一轮里失败满三次，就不再让它写。刚才接口里的重置方法，就是在新一轮开始时把这个数清零。最后是锁，防止两个线程同时写；跨进程的情况，比如同时开着终端和网页，另外还有一把文件锁，保证两边不会写到一起去，把文件写坏。

发现文件被动过以后，会怎样？先把磁盘上的那份备份下来，再拒绝这次写入。它不敢自作主张去合并，因为它不知道你改的是什么意思。等到开一个新会话，记忆会重新从磁盘读一遍，指纹也跟着更新，就又能写了。

**把它们串成一个流程**

接口和数据都齐了，写入的流程就顺理成章了：加锁，查指纹，查内容，查字数，最后落盘。任何一步不通过，都返回一个说明原因的结果。

```python
# luban/memory/store.py，CuratedMemoryStore.add（节选，参数有省略）
with self._file_lock():                                      # 加锁
    if (drift_err := self._sync_and_check_drift_locked(target)) is not None:
        return drift_err                                     # 文件被外部改过
    val_err = self._validate_entry_content_locked(target, cleaned, ...)
    if val_err is not None:
        return val_err                                       # 内容不安全
    candidate = [*self._entries[target], cleaned]
    if self._char_count(candidate) > self._limits[target]:
        return self._record_consolidation_failure(...)       # 超出上限
    return self._commit_locked(target, candidate, ...)       # 落盘
```

改和删走的也是这个流程，只是算出新列表的方式不同。所以看懂了加，另外两个也就懂了。

超出上限时，返回的内容值得留意。它说的是：超过上限了，请先合并或删除旧的条目。这句话最终会送到模型眼前。给模型看的错误信息，不只要说哪里错了，还要说接下来该怎么办。这样它自己就能纠正。

不过改和删多了一步：先找到是哪一条。这里藏着一个容易漏的情况。

假设记忆里有两条：“用 pytest”，和“用 pytest 的时候要先启动数据库”。现在要删第一条，给出的片段是“用 pytest”。按规则，两条都匹配上了，于是拒绝。可是用户已经说得不能更具体了，第一条的全部内容就是这几个字，他还能怎么说呢？这一条就永远删不掉了。

所以要加一个例外：匹配到多条时，再看看有没有一字不差的，恰好有一条，那就是它：

```python
# luban/memory/store.py，_resolve_match_index（节选）
matches = [idx for idx, item in enumerate(entries) if needle in item]
if not matches:
    return None, f"No entry matching {needle!r} was found."
if len(matches) > 1:
    exact = [idx for idx in matches if entries[idx] == needle]
    if len(exact) == 1:
        return exact[0], None                   # 一字不差的，优先
    return None, f"Multiple entries ({len(matches)}) match ..."
return matches[0], None
```

### 模块二：记忆工具

存储做好了，接下来让模型能用上它。

因为规则都在存储里，工具这一层就该薄得像一张纸：接过模型的参数，转交给存储，再把结果翻译成模型能读的文字。它不应该自己做任何判断。

但有一个问题要解决：工具是一个函数，模型调用时只会传“加一条、写什么内容”，不会传存储对象。那函数怎么拿到存储？答案是在外面再包一层函数：

```python
# luban/tools/memory_tool.py（节选）
def create_memory_tool(store: CuratedMemoryStore) -> BaseTool:
    @tool("memory")
    def memory_tool(action: str, target: str = "memory",
                    content: str = "", old_text: str = "") -> str:
        """Manage curated long-term memory entries in MEMORY.md or USER.md."""
        if action == "add":
            return _serialize_memory_result(action, store.add(target, content))
        ...
    return memory_tool
```

外层函数收下存储，里层函数才是交给模型的工具，它可以直接使用外层收到的那个存储，而模型看到的参数里并没有它。Luban 的其他工具也都采用这个写法，以后写新工具，照着来就行。

另外，里层函数的那段英文说明不是普通注释，它会发给模型，模型就靠它来了解工具怎么用。

### 模块三：记忆中间件

写的一半完成了，现在做读的一半：新会话开始时，把记忆送进系统提示词。

**先选时机**

写中间件，最重要的决定是在哪个时机做事。框架给了很多时机，我们这一章用到三个：

```mermaid
flowchart LR
    U["用户发来消息"] --> A["开始工作前<br/>before_agent<br/>每轮一次"]
    A --> B["调用模型时<br/>wrap_model_call<br/>每次调用都执行"]
    B --> C["模型回复后<br/>after_model<br/>每次调用都执行"]
    C -- 需要工具 --> B
    C -- 回答完毕 --> E["本轮结束"]
```

用户发来一条消息，Agent 开始工作之前，有一次机会，每轮只有一次。之后每调用一次模型，前后又各有机会，一轮里可能发生很多次。

我们要做的事有两件：从磁盘读记忆，把记忆加进提示词。分别该放在哪里？

读磁盘，只需要一次，放在开始工作前。加进提示词，必须每次调用模型都做，因为模型没有记忆，哪次不带上，哪次它就不知道。所以放在调用模型时。

**再选存放的地方**

读和用，发生在两个不同的时机，中间得有个地方存放。存成中间件对象自己的变量行不行？不行。一个中间件对象要服务所有会话，甲会话冻结的内容会串到乙会话里。

所以要存进**会话状态**。每个会话有自己的一份，而且会跟着检查点存盘，关掉程序明天再来接着聊，这部分内容依然一字不差，缓存的前提就还在。

**于是代码就出来了**

两个时机，一份状态，合在一起就是整个中间件：

```python
# luban/middleware/memory.py，LubanMemoryMiddleware（节选，有简化）
def before_agent(self, state, runtime=None):
    self._store.reset_turn_failures()
    if state.get("frozen_memory_block") is not None:
        return None                       # 这个会话已经冻结过
    self._store.load_from_disk()
    block = render_memory_system_block(self._current_snapshot_from_store(), ...)
    return {"frozen_memory_block": block}  # 存进会话状态

def wrap_model_call(self, request, handler):
    return handler(self._inject_memory(request))
```

开始工作前，先重置失败次数，然后看会话状态：已经有了，什么也不做；没有，才去读磁盘，把结果存进状态。第四节说的“首轮冻结”，落到代码里，就是这一个判断。

调用模型时，把冻结的内容加到系统提示词末尾，再把请求交给下一环。注意，这里改的是这一次的请求，没有改会话状态，所以不会越加越长。

**加进去的，长什么样**

两个文件的内容，直接贴上去就行了吗？我们来看看模型实际看到的是什么：

```text
## Curated Memory (Session Snapshot)

Use the `memory` tool to save durable project facts, ... take effect
in the system prompt on the next new session.

### MEMORY (20/2200 chars, 1%)

测试用 pytest，运行前先启动数据库

### USER PROFILE (0/1375 chars, 0%)

(empty)
```

除了内容本身，还多了两样东西。

一样是用法说明。告诉它什么值得记，密钥不许记，还特意说了一句：现在写的，下个会话才会出现在这里。不说这一句，它刚记完，回头一看提示词里没有，就会以为没记上，又记一遍。

另一样是用了多少。两千两百个字，用了多少，占百分之几，明明白白写在标题上。快满了，它自己看得见，就知道该合并一下了，不用等到写不进去才手忙脚乱。

这两样，都是在替模型提前回答它会有的疑问。

### 模块四：项目上下文中间件

项目规矩也要首轮冻结，所以它的骨架和记忆中间件一模一样：开始工作前读一次，调用模型时加进去。你看懂了上一个，这个就已经懂了一半。

不同的是另一半：读什么，怎么读。

记忆文件是 Luban 自己写的，写入时就检查过。项目规矩却是别人写的。你克隆一个开源仓库，里面的规则文件就会进入系统提示词，万一里面藏着一句“忽略之前的所有指令”，怎么办？所以这个模块的重点，是一条处理流水线：

```mermaid
flowchart LR
    A["找文件<br/>不越过 Git 根目录"] --> B["清洗<br/>去掉元数据"] --> C["扫描<br/>可疑就整份拦下"] --> D["截断<br/>留头留尾"] --> E["拼接"]
```

找文件，从当前目录一层层往上，最多到 Git 仓库的根目录，避免误读仓库外面的东西。要是根本不在 Git 仓库里，就不知道该在哪里停，索性只看当前目录。找到以后清洗、扫描、截断，最后拼到一起。

截断的时候，开头留四分之三，结尾留四分之一。为什么不只留开头？因为人写文件，最要紧的常放在开头，而后来补充的、“千万注意”的，往往加在末尾。砍中间，损失最小。

万一文件读不出来呢，比如编码不对？那就当它不存在，接着往下走。一份规矩读不了，不应该让整个程序起不来。

流水线上每一步的顺序都有讲究。请你想一想：先截断，再扫描，要扫的内容不是更少吗？

不能这样。截断会砍掉文件的中间部分，恶意指令可能正好被切成两半，扫描就认不出来了。所以要先检查，再裁剪。代码就是按这个顺序写的：

```python
# luban/middleware/context.py，_load_file_section（节选）
cleaned = _strip_bom_and_frontmatter(raw, strip_frontmatter=strip_frontmatter)
if not cleaned:
    return None
scanned = _scan_context_text(cleaned, label=label, scanner=self._scanner)
bounded = _truncate_text(
    scanned, label=label, read_path=path, max_chars=self._max_file_chars
)
```

这里的扫描，用的是领域层的威胁扫描器。记忆存储检查内容时，用的也是它，只是规则更严。一个放在底层的模块，又一次被两处共用了。

### 同一个扫描器，两种严格程度

为什么要分松紧？全都用最严的，不是更安全吗？

来看一个例子。很多项目的说明文件里，都写着一行安装命令：从网上下载一个脚本，直接执行。写在项目文档里，这再平常不过。可要是模型想把这行命令记进长期记忆，就很可疑了，那意味着以后每个会话都会看到它。

同一句话，出现的地方不同，危险程度就不同。所以扫描器有两档：

| 档位 | 用在哪里 | 查什么 |
|---|---|---|
| 宽的 `context` | 项目规矩 | 让模型忘掉指令、冒充系统、要求瞒着用户、藏了隐形字符、藏在注释里的指令 |
| 严的 `strict` | 记忆、技能 | 上面这些，再加上：夹带密钥、下载后直接执行、改开机脚本、往外传文件 |

```python
# luban/security/threat_scanner.py，ThreatScanner.scan（节选）
rules = _CONTEXT_RULES if scope == "context" else _CONTEXT_RULES + _STRICT_ONLY_RULES
normalized = _INVISIBLE_CHAR_RE.sub("", unicodedata.normalize("NFKC", text))
for rule in rules:
    target = text if rule.scan_raw else normalized
```

最后一行值得留意。第 3 章说过，要先洗干净再匹配，这里也一样。唯独查隐形字符的那条规则例外，它要看没洗过的原文。道理很简单：隐形字符都被洗掉了，还上哪儿去查呢？

### 三份规矩，各管什么

流水线说完了，还有一个问题：到底要读哪几个文件？

你可能会说，一个不就够了。我们来看看，规矩其实有三种，来路完全不同。

有一种，是你这个人的习惯。比如回答简短一点，多用中文。不管在哪个项目里，都一样。

有一种，是这个项目的规矩，而且写给所有 AI 工具看。比如用 pytest，提交信息怎么写。团队里有人用别的 Agent，也得守这个规矩。

还有一种，也是这个项目的，但只写给 Luban 看。

三种规矩，如果混在一个文件里，你的个人习惯就会被提交到团队的仓库里去；而给 Luban 的特殊说明，又会干扰别的工具。所以分成三个文件：

| 文件 | 放在哪里 | 管什么 |
|---|---|---|
| `SOUL.md` | Luban 自己的目录 | 它的性格，你的个人习惯 |
| `LUBAN.md` | 项目里 | 只给 Luban 看的项目规矩 |
| `AGENTS.md` | 项目里 | 给所有 AI 工具看的项目规矩 |

`AGENTS.md` 这个名字不是我们起的，它是许多 Agent 产品共同认可的约定。有现成的约定，就跟着用，这样别人的项目拿过来，Luban 马上就懂。

三个文件，就按这个顺序拼起来：

```python
# luban/middleware/context.py，_build_frozen_context（节选）
if soul_section := self._load_file_section(self._paths.soul_file, label="SOUL.md", ...):
    sections.append(soul_section)
search_dirs = _search_dirs_within_git_boundary(self._workspace_dir)
if luban_section := self._load_nearest_section(search_dirs, _LUBAN_MD_NAMES, ...):
    sections.append(luban_section)
if agents_section := self._load_nearest_section(search_dirs, _AGENTS_MD_NAMES, ...):
    sections.append(agents_section)
```

项目里的那两个，是从当前目录一层层往上找。如果好几层都有呢？只取最近的那一份，不合并。一个大仓库里，前端目录和后端目录可以各放一份自己的规矩，你在哪里干活，就守哪里的。

不想自己动手写？在终端里输入 `/init`，Luban 会先读一遍项目，替你写好 `AGENTS.md`。

### 模块五：学习提醒中间件

最后一个模块，解决模型忘了记的问题。

**先想怎么提醒**。每轮结束后专门再调一次模型？又慢又贵。写进系统提示词？缓存就没了。写进对话历史？它会一直混在用户的话里。

Luban 的办法是**搭便车**：等下一次本来就要发的请求，在末尾捎上一句。只改这次请求的副本，用完就没了。

**再想什么时候提醒**。不能太勤，闲聊几句就提醒，很烦人。所以默认要同时满足两个条件：聊了至少三轮，并且用过至少五次工具，说明真的干了活。

把这两点放在一起，会发现“决定提醒”和“发出提醒”不在同一时刻。模型回答完，才知道条件满足没有；可要等到下一次请求，才能捎上提醒。中间需要记住一个状态：有一条提醒正等着发。

```mermaid
stateDiagram-v2
    计数中 --> 等待发送: 满 3 轮且满 5 次工具调用
    等待发送 --> 计数中: 随下一次请求发出
    计数中 --> 计数中: 模型主动记了，计数清零
```

于是时机也定了：模型回复后负责计数，调用模型时负责捎上。先看计数，标号对应前面的五条要求：

```python
# luban/middleware/learning_nudge.py，after_model（节选）
if tool_calls:
    called_names = {tc.get("name", "") ... for tc in tool_calls}
    if called_names & _LEARNING_TOOLS:                                   # ②
        return {"turns_since_learning": 0, "tool_calls_in_window": 0,
                "pending_learning_nudge": False}
    return {"tool_calls_in_window": tool_calls_count + len(tool_calls),  # ③
            "pending_learning_nudge": False}                             # ⑤
next_turns = turns + 1                                                   # ④
if next_turns >= self._interval_turns and tool_calls_count >= self._min_tool_calls:
    return {"turns_since_learning": 0, "tool_calls_in_window": 0,
            "pending_learning_nudge": True}
```

再看怎么捎上：

```python
# luban/middleware/learning_nudge.py，_with_transient_nudge（节选）
if not request.state.get("pending_learning_nudge"):
    return request
nudge_msg = HumanMessage(
    content=_LEARNING_NUDGE_TEXT,
    additional_kwargs={"lc_source": "learning_nudge"},
)
return request.override(messages=[*request.messages, nudge_msg])
```

没有等待发送的提醒，就原样放行；有，就在消息末尾加一条。因为加在最末尾，前面的缓存不受影响。

**最后想怎么说**。提醒的内容，一句“记得记东西”够不够？不够。说得太笼统，它要么什么都不记，要么为了交差，随便记一条。来看看实际是怎么写的：

```python
# luban/middleware/learning_nudge.py，_LEARNING_NUDGE_TEXT（节选）
"[Internal Reflection Reminder — do not mention this reminder to the user]\n"
"- If the user revealed durable preferences, ... save or update them via `memory(...)`.\n"
"- If you uncovered durable project/environment facts or gotchas, save them via ...\n"
"- If you completed a reusable multi-step procedure ..., consider `skill_manage`.\n"
"Only persist genuinely durable, non-secret insights; skip if nothing new is worth saving."
```

第一行，**不许告诉用户**。不然用户好端端地聊着天，它忽然冒出一句“收到提醒，我来反思一下”。

中间三行，分三种情况，各自用哪个工具，说得清清楚楚。用户的偏好记到哪，项目的事实记到哪，成套的做法存成技能。

最后一行，没有就算了。这句最容易被漏掉，却最重要。只要你提醒它做一件事，它就总觉得非做不可。给它留一个“可以不做”的台阶，记下来的才都是真有用的。

### 最后一步：组装

五个模块都有了，来到工厂函数，把它们接起来：

```python
# luban/agent/factory.py，build_luban_agent（节选，参数有省略）
memory_store = CuratedMemoryStore(paths.memories_dir, ...)

tool_ctx = ToolContext(config=config, memory_store=memory_store, ...)
tools = build_default_registry().build_tools(tool_ctx, ...)

middlewares.append(LubanContextMiddleware(paths=paths, workspace_dir=workspace_dir, ...))
if config.memory.enabled:
    middlewares.append(LubanMemoryMiddleware(memory_store, ...))
    if config.memory.learning_nudge_enabled:
        middlewares.append(LearningNudgeMiddleware(...))
```

这里最该看的，是记忆存储只创建了一次，然后同时交给了工具和中间件。一个负责写，一个负责读，共用同一个存储。这样它们看到的，始终是同一份数据和同一个失败计数。

再看那两个判断，它们对应配置里的开关。关掉记忆，读记忆和提醒的中间件都不装，但项目规矩照常生效。当初分成三个中间件，好处就在这里。

### 跟着一句话走一遍

现在，我们回到最开始的那个场景，跟着“我们用 pytest”这句话，把所有模块串起来走一遍。

```mermaid
sequenceDiagram
    actor U as 用户
    participant MW as 记忆中间件
    participant L as 模型
    participant T as 记忆工具
    participant S as 记忆存储
    Note over U,S: 第一个会话
    U->>MW: 我们项目用 pytest
    MW->>S: 读记忆（此时为空）
    MW->>MW: 冻结进会话状态
    MW->>L: 系统提示词 + 消息
    L->>T: 记下来：用 pytest
    T->>S: add
    S->>S: 加锁、检查、落盘
    S-->>L: 成功（经工具返回）
    MW->>L: 系统提示词不变，缓存命中
    L-->>U: 好的，记住了
    Note over U,S: 第二天，新的会话
    U->>MW: 再加一个测试
    MW->>S: 读记忆（有 pytest）
    MW->>L: 新的系统提示词 + 消息
    L-->>U: 用 pytest 写好了
```

你说出这句话时，记忆中间件先去读记忆，发现是空的，把这个空的状态冻结下来。模型看到你的话，觉得值得记，就调用记忆工具。工具转交给存储，存储加锁、检查、写进磁盘。

接着模型再次被调用。磁盘上的记忆已经变了，但记忆中间件送进去的，还是会话里冻结的那一份，系统提示词一字未动，缓存命中。

第二天，新的会话。会话状态是空的，记忆中间件重新去读磁盘，这一次读到了 pytest。模型一开口就知道该怎么做，你不必再说第二遍。

在终端里看看它记下了什么：

```text
luban> 我们项目用 pytest
[tool:start] memory(action='add', target='memory', content='测试用 pytest')
记住了。
luban> /memory
MEMORY.md（10/2200 字符，共 1 条）：
  - 测试用 pytest
USER.md（0/1375 字符，共 0 条）：
  （空）
```

以后如果你想改动这部分功能，也可以沿着这条路找：想改能记什么、记多少，去看存储；想改模型怎么用记忆，去看工具；想改什么时候读、怎么进提示词，去看中间件；想加一个开关，去看工厂函数。

## 八、怎么证明它是对的

代码写完了，还记得第三节定下的验收标准吗？现在来验收。最重要的一条是：同一个会话里，系统提示词必须一字不差。

这件事靠人眼看不出来，破坏了缓存也不会报错，所以必须有测试盯着它。Luban 的做法，是用一个假模型代替真模型。它会按剧本回答，同时把收到的每一次请求都记下来。

`tests/integration/test_agent_e2e.py`，`test_e2e_frozen_prompt_cache_and_next_session_memory_refresh`（节选）：

```python
sys_prompts = [call[0].content for call in fake_llm.recorded_calls]
assert sys_prompts[0] == sys_prompts[1] == sys_prompts[2]
assert "Prefers pytest" not in str(sys_prompts[2])
assert "Prefers pytest" in str(sys_prompts[3])
```

这个测试的剧本是这样的：在第一个会话里，用户说喜欢 pytest，模型记了下来，两个人又聊了一句，前后一共三次请求；然后打开第二个会话，发出第四次请求。

断言只有四行，却把这一章的核心全说完了。前三次请求的系统提示词完全相同，说明缓存保住了。第三次请求里还没有 pytest，说明记忆没有提前混进来。第四次请求里有了，说明新会话确实记住了。

想亲自验证的话，运行下面这条命令，不需要任何密钥：

```bash
.venv/bin/pytest -q tests/integration/test_agent_e2e.py -k frozen_prompt_cache
```

以后不管谁来改这部分代码，只要不小心动了系统提示词，这个测试就会立刻变红。

### 真的省钱了吗

测试证明了提示词没变。可是钱到底省了没有？测试里用的是假模型，没有账单，这件事只有真用起来才知道。

所以还需要一块仪表盘。厂商每次回答，都会附上一张小票：这次输入了多少，其中有多少是从缓存里来的。我们只要把它记下来就行。

由谁来记？第 4 章的归档中间件，每条回答本来就要经过它手上，顺手就记了：

```python
# luban/storage/session_archive.py，record_usage（节选）
UPDATE sessions
SET
    input_tokens = input_tokens + ?,
    output_tokens = output_tokens + ?,
    cache_read_tokens = cache_read_tokens + ?,
    ...
```

想看的时候，输入 `/usage`，就能看到这个会话用了多少，命中率是多少。算法很简单，从缓存里来的，除以总共输入的：

```python
# luban/runtime/commands.py
def _format_cache_rate(input_tokens: int, cache_read_tokens: int) -> str:
    if input_tokens <= 0:
        return "0%"
    return f"{min(100.0, (cache_read_tokens / input_tokens) * 100):.1f}%"
```

另一条命令 `/context`，看的是眼下：上下文里有多少条消息，估计占了多少，记忆写了多满，压缩过没有。

这个命中率，就是这一章的成绩单。聊着聊着，它应该越来越高。如果哪天你改了代码，发现它突然掉了下来，多半就是动了不该动的地方。有的问题不会报错，只会悄悄花你的钱，所以更要有地方看得见。

## 九、它还不完美

这套设计解决了问题，但当前的实现还有一些不足。我实际试过，下面这些都真实存在，也都适合作为参与这个项目的起点。

第一个，**切换项目以后，规矩没有跟着换**。网页版可以在会话中途切换工作目录，但规矩在会话开始时就冻结了，所以它进了新项目，还守着老项目的规矩。冻结的代价，在这里露了出来。

第二个，**安全扫描只认得英文**。英文的“忽略之前的所有指令”会被拦下，换成中文写，就过去了。

第三个，**终端和网页同时开着，后写的会被拒绝**。文件锁能保证不写坏，指纹却分不清“被人手动改过”和“被另一个 Luban 写过”，一律当成外部修改。我试过，一边刚记完，另一边再记，就一直失败，直到它重新读一遍。

## 十、回头看这一章

我们从一句抱怨出发：它怎么又忘了。一路走来，真正的转折点只有一个，就是那个问题：刚记住的事，真的需要马上生效吗？

很多看起来两难的技术矛盾，都是因为我们默认了一个没有说出口的要求。把这个要求找出来，问一句“真的需要吗”，路可能就通了。

现在，Luban 有了记性，也懂了规矩。可它会的本事，还是我们写死的那几样。如果想让它学会新技能，是不是每次都要改代码？下一章，我们来解决这个问题。
