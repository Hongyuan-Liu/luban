# 第 7 章　跑得远，也停得住

## 一、四十遍同样的错误

你交给 Luban 一个大任务，放心地去开会了。一小时后回来，看到的是这样的画面：

它想运行测试，命令里有个路径写错了。失败。它看了看报错，改都没改，又执行了一遍。失败。再来一遍。失败。就这样执行了四十遍，账单蹭蹭地涨，事情一点没做成。

更糟的是，它停下来的时候，什么都没说。你看着屏幕，不知道它做到了哪一步，为什么停，接下来又该怎么办。

长任务会遇到的麻烦，总结起来就是三种：**停不下来，装不下了，断了接不上。** 第二种留到下一章，这一章先解决一头一尾：怎么停下来，停下来以后怎么接上。

## 二、把需求拆开

先看“停不下来”。它其实包含了好几种失控。反复失败，是在同一个地方撞墙。还有一种是兜圈子，每一步都成功，就是永远做不完。再有一种是太慢，卡在某个地方，半天没有动静。三种情况，要有三种刹车。

再看“断了接不上”。不管是刹车触发，还是用户取消，对话都可能停在一个很尴尬的地方。怎么收拾残局，让它还能继续？

验收标准是：任何一轮对话，都一定会在有限的步数和时间内结束；结束的时候，要告诉用户为什么；无论怎么结束的，下一句话都能正常接上。

## 三、三种刹车，该装在哪

先想刹车。LangGraph 自带一个限制，叫递归上限，走够一定的步数就强制停止。用它够吗？

不太够。它数的是图里的每一步，调用模型算一步，执行工具算一步，中间件也算。你想说“最多调用五十次模型”，却没法准确地换算成多少步。而且它看不出“反复失败”，在它眼里，失败的四十遍和成功的四十遍没有区别。

所以我们要自己装。三种刹车，分别该装在哪里？

**反复失败**，要看工具的结果，所以装在执行工具的时候。**兜圈子**，数的是调用模型的次数，所以装在调用模型之前。这两个都发生在循环的内部，适合放在中间件里。

而**超时**，是要在外面看着表，不管里面在干什么，时间一到就叫停，所以装在运行时里。

```mermaid
flowchart TD
    subgraph R["运行时：看着表，超时就叫停"]
        A["调用模型<br/>先数一数：第几次了"] --> B["执行工具<br/>看结果：连续失败几次了"]
        B --> A
    end
```

至于框架自带的递归上限，也没有丢掉，而是留作最后一道保险，设得比我们自己的刹车松一些。松多少？模型每被调用一次，图里前前后后要走好几步，所以 Luban 把允许的次数乘以八，再加十六：

```python
# luban/runtime/session.py，run_turn（节选）
recursion_limit = max(1, int(self.config.loop.max_iterations)) * 8 + 16
```

这不是一个算得很精确的数，只要保证它不会比我们的刹车先响就行。先响了，用户看到的就是框架的报错，而不是我们准备好的说明。

## 四、停下来之后，才是真正的难题

刹车装好了，一踩，停住了。然后呢？

这里有一个很容易被忽略的陷阱。我们来看看，停下来的那一刻，对话是什么样子：

```mermaid
flowchart LR
    U["用户：跑一下测试"] --> A["模型：我要调用工具<br/>编号 c1"] --> X["？<br/>这里本该有 c1 的结果"]
```

模型说了要调用工具，编号是 c1。按照约定，后面必须跟着一条编号 c1 的结果。可我们在中间踩了刹车，结果没有了。

许多厂商的接口会检查这件事，有请求没有结果，就直接拒绝。

好在 DeepAgents 替我们想到了这一点。它自带一个中间件，在下一轮开始的时候，会检查有没有缺失的结果，有就补上一条。我试过，哪怕 Luban 自己什么都不做，下一句话也能接得上。

那是不是就不用管了？还不够，因为有三件事，框架不会替我们做。

第一，**它只会说“没有完成”，不会说为什么**。是熔断了，还是超时了，只有我们自己知道。模型不知道原因，下一轮就很可能再犯一次。

第二，**它不会告诉用户**。对话停在半截，没有一句收尾的话，就是开头那个让人摸不着头脑的画面。

第三，**它要等到下一轮才补**。在那之前，存着的对话是残缺的；而且第 4 章说过，还有一份归档，框架根本不知道它的存在。

所以，停下来不难，难的是停得明白。凡是刹车让它停下的，都要当场收拾好：缺的结果补上，写清原因，再留一句话给用户。

这个收拾的动作，叫**状态修补**。它才是这一章的核心。

## 五、划分模块

模块很简单，就两块：

**循环护栏**，是一个中间件，管反复失败和兜圈子。

**运行时**，负责计时、接住各种异常、修补状态。

```text
luban/
├── middleware/loop_guard.py   循环护栏
└── runtime/session.py         计时、修补
```

循环护栏为什么不直接把修补也做了？因为它只是个中间件，看到的是循环的内部；而且会让对话停下来的不止它一个，还有超时，还有用户取消。修补应该放在所有停止的必经之路上，那就是运行时。

所以两边的分工是：护栏发现不对，抛出一个异常；运行时接住异常，收拾残局。至于框架自带的那个中间件，就留作最后的保险。

## 六、详细设计：要写哪些类和函数

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 反复失败要停 | `LoopGuardMiddleware.wrap_tool_call()` | 工具调用 → 结果，或熔断 |
| 兜圈子要停 | `LoopGuardMiddleware.before_model()` | 无 → 放行，或超限 |
| 太久要停 | `run_turn()` 里的计时 | 剩余时间 → 正常，或超时 |
| 看得出软失败 | `_failure_reason_from_message()` | 工具消息 → 失败原因，或空 |
| 并发时不串数 | `loop_guard_turn_scope()` | 无 → 一个新的计数字典 |
| 停下后能接上 | `_repair_interrupted_turn()` | 会话编号、说明 → 修补好的状态 |

```mermaid
classDiagram
    class LoopGuardMiddleware {
        -_max_consecutive_failures
        -_max_iterations
        -_raise_on_trip
        +before_agent(state)
        +before_model(state)
        +wrap_tool_call(request, handler)
        -_record_success()
        -_record_failure(tool_name, call_id, reason)
        -_get_state()
    }
    class _TurnGuardState {
        +failures
        +last_tool
        +model_calls
    }
    class LoopCircuitBreakerError {
        +tool_name
        +failure_count
        +last_error
    }
    class LoopIterationLimitError {
        +max_iterations
    }
    class AgentSessionRuntime {
        +run_turn()
        -_repair_interrupted_turn()
    }
    LoopGuardMiddleware --> _TurnGuardState : 计数
    LoopGuardMiddleware ..> LoopCircuitBreakerError : 抛出
    LoopGuardMiddleware ..> LoopIterationLimitError : 抛出
    AgentSessionRuntime ..> LoopCircuitBreakerError : 接住
    AgentSessionRuntime ..> LoopIterationLimitError : 接住
```

看看图里那两个异常类。为什么要专门定义，不用普通的运行错误？

因为运行时接住之后，要分情况处理：熔断了，要说是哪个工具、失败几次；超次数了，要说上限是多少。如果只是一个普通的错误，运行时就只能去翻错误信息里的文字，猜是哪一种。专门的类，把这些信息作为字段带上，谁都不用猜。

### 类一：LoopGuardMiddleware 的实现要求

1. 每一轮开始，计数清零。
2. 每次调用模型前，先检查再加一；达到上限就抛异常。
3. 工具执行后，判断成没成。成功清零，失败加一。
4. 换了工具，失败次数从一重新数。
5. 暂停的信号必须放行，不能算失败。
6. 达到上限，按开关决定抛异常，还是返回警告。
7. 计数不能跨会话、跨代理串在一起。

### 函数一：run_turn 的异常出口

所有的停法，最后都会变成异常，来到运行时。对这里的要求是：

1. 三种刹车，加上框架自己的步数上限，都算正常结束：修补、通知、返回结果。
2. 用户取消：修补，然后把取消的信号继续抛出。
3. 其他错误：通知界面，继续抛出。
4. 对外的文字，先去掉密钥再显示。
5. 不管哪一种，都要留下一条运行记录；而记录失败，不能影响结果。

把它们画成一张表，就是：

| 停法 | 停止原因 | 修补 | 之后 |
|---|---|---|---|
| 连续失败 | `circuit_breaker` | 是 | 返回结果 |
| 次数用尽、步数用尽 | `max_iterations` | 是 | 返回结果 |
| 超时 | `timeout` | 是 | 返回结果 |
| 用户取消 | `cancelled` | 是（等审批时除外） | 继续抛出 |
| 其他错误 | `error` | 否 | 继续抛出 |

写代码之前，先把这张表列出来，代码就只是照抄了。凡是分支很多的函数，都值得先画一张表。表里哪一格空着，就是你还没想到的情况。

### 函数二：_repair_interrupted_turn

```python
# luban/runtime/session.py
async def _repair_interrupted_turn(
    self, thread_id: str, escalation_text: str, stop_reason: str, *,
    bundle: LubanAgentBundle | None = None,
) -> None: ...
```

1. 找出所有没有结果的工具调用，各补一条。已经有结果的，不能碰。
2. 最后加一句模型的话，说明为什么停。
3. 归档里还没写的，补写进去，这一句也要写。
4. 更新“归档写到第几条”，要把补的这几条也算上，否则下一轮会重复写。
5. 写回时，标明已经到了最后一步，不留尾巴。
6. 用的是这一轮开始时的那个 Agent，而不是现在的。

第六条对应那个参数。一轮跑到一半，用户可能换了模型，当前的 Agent 已经不是原来那个了，要修的是原来那一个。

## 七、逐个模块，从设计到实现

### 循环护栏：先学会看出失败

要数连续失败了几次，前提是能看出来它失败了。这比想象中难。

你可能以为，工具失败了就会抛异常。但大部分工具并不会。命令执行失败，它会很正常地返回一段文字，说“退出码是一”。在框架看来，这就是一次成功的调用。我们把这种叫**软失败**：没有报错，但事情没办成。

所以要自己判断。把各种失败的样子列出来，一个个检查：

```python
# luban/middleware/loop_guard.py，_failure_reason_from_message（节选）
text = _extract_text(message.content).lstrip()
if getattr(message, "status", None) == "error":
    return text or "Tool returned error status"
...
if text.startswith(_ERROR_PREFIXES) or _is_nonzero_exit_code_prefix(text):
    return text
cmd_fail = _COMMAND_FAILED_EXIT_CODE_RE.search(text)
if cmd_fail is not None and int(cmd_fail.group(1)) != 0:
    return text
return None
```

状态标着错误的，是失败。开头写着“错误”的，是失败。退出码不是零的，是失败。都不是，才算成功。

省略的那几行，处理的是另一种写法：有的工具不把退出码写在文字里，而是放在附带的数据里，也要翻出来看一看。

还有一种更隐蔽的。有的工具返回的根本不是一条消息，而是一条指令，要框架去更新状态，消息夹在指令里面。所以在判断之前，还有一步拆包：

```python
# luban/middleware/loop_guard.py，_failure_reason_from_result（节选）
if isinstance(result, ToolMessage):
    return _failure_reason_from_message(result)
if isinstance(result, Command) and isinstance(result.update, Mapping):
    for msg in result.update.get("messages") or ():
        if isinstance(msg, ToolMessage):
            reason = _failure_reason_from_message(msg)
            if reason is not None:
                return reason
```

谁会返回指令？派活的那个工具就是。不拆这个包，里面的错误消息，护栏是看不见的。

### 循环护栏：数数，然后刹车

能看出失败，剩下的就是数数：

```python
# luban/middleware/loop_guard.py，_record_failure（节选）
counters = self._get_state()
if tool_name == counters.last_tool:
    counters.failures += 1
else:
    counters.last_tool = tool_name
    counters.failures = 1
if counters.failures < self._max_consecutive_failures:
    return None
if self._raise_on_trip:
    raise LoopCircuitBreakerError(tool_name, counters.failures, reason) from cause
return ToolMessage(...)   # 警告模型：别再试了，换个办法
```

同一个工具连续失败，就加一；换了工具，从一重新数；只要有一次成功，就清零。达到上限，默认是三次，就刹车。

刹车有两种踩法。一种是**硬刹车**，抛出异常，整轮停下。另一种是**软刹车**，不停，而是给模型一句警告：这个办法行不通，换一个。

什么时候用哪种？主代理用硬刹车，因为停下来可以交给用户处理。子代理用软刹车。第 9 章会讲到子代理，它是主代理派出去干活的，如果它一遇到问题就把整个任务炸掉，那就太脆弱了。

这里还要小心一件事。同一个程序可能同时跑着好几个会话，主代理里面又套着子代理，如果大家共用一个计数器，就全乱了。所以每一轮对话都有自己的一套计数器，每个护栏又有自己的一格，互不干扰。代码里那个获取状态的方法，做的就是这件事。

还有一种刹车，数的是调用模型的次数。它的代码更短，但顺序不能错：

```python
# luban/middleware/loop_guard.py，before_model（节选）
counters = self._get_state()
if self._max_iterations is not None and counters.model_calls >= self._max_iterations:
    raise LoopIterationLimitError(self._max_iterations)
counters.model_calls += 1
```

**先检查，后加一。** 上限是五十，那么第五十次检查时，计数是四十九，放行；第五十一次，计数是五十，拦下。正好允许五十次。要是先加一再检查，用同样的大于等于，就只允许四十九次了。这种差一的错误，是写计数器时最常见的。

### 这个计数器，到底该放在哪

“每一轮都有自己的一套计数器”，这句话说起来轻松，做起来要试错好几次。我们来走一遍。

**第一版，放在护栏自己身上**，当作一个普通的属性。只有一个会话的时候，完全没问题。可是网页版里，两个会话共用同一个护栏。甲失败了两次，乙失败了一次，加起来三次，乙被熔断了。乙很冤枉。

**第二版，放进会话状态里。** 每个会话的状态是隔离的，不会串。可是框架有个规定：一个环节对状态的修改，要等这个环节结束才能看到。模型如果一口气调用了三个工具，它们是同时开始的，互相看不见对方刚刚失败了。

**第三版，放进“上下文变量”里。** 这是 Python 提供的一种特殊变量，每个异步任务都有自己的一份，互不干扰。这回会话之间隔开了。

可是又冒出来一个问题。工具是在子任务里执行的。子任务启动的时候，会把上下文变量复制一份。它在自己那份里加了一，外面的那份却没有变。于是永远数不到三。

**最终版**，在上下文变量里放的不是一个数字，而是一个字典：

```python
# luban/middleware/loop_guard.py（节选）
@contextmanager
def loop_guard_turn_scope() -> Iterator[None]:
    token = _TURN_GUARD_REGISTRY.set({})
    try:
        yield
    finally:
        _TURN_GUARD_REGISTRY.reset(token)
```

妙处在哪里？子任务复制的时候，复制的是“指向字典的那个箭头”，而不是字典本身。所以大家手里的箭头各是各的，指的却是同一个字典。在字典里加一，所有人都看得到。

而每一轮开始的时候，运行时都会放一个全新的字典进去，所以不同的轮次之间又是隔开的。

最后，在字典里面，再按护栏的身份分格子，主代理一格，子代理一格：

```python
# luban/middleware/loop_guard.py，_get_state（节选）
registry = _TURN_GUARD_REGISTRY.get()
if registry is not None:
    st = registry.get(id(self))
    if st is None:
        st = _TurnGuardState()
        registry[id(self)] = st
    return st
```

### 有一种“异常”，不是失败

护栏还要处理真的抛异常的情况。最容易想到的，是把所有异常都接住，算作一次失败。

这样写，会把第 3 章的审批弄坏。

为什么？因为 LangGraph 的“暂停”，在底层就是靠抛出一个特殊的异常来实现的。它从最里面一路往外抛，抛到最外面，框架接住了，就知道该停下来。如果护栏在半路上把它接住，当成失败处理，暂停就失效了。

所以要先把这一种放过去，剩下的才记一次失败：

```python
# luban/middleware/loop_guard.py，wrap_tool_call（节选）
try:
    result = handler(request)
except GraphBubbleUp:
    raise                      # 这是暂停的信号，原样放行
except Exception as exc:
    tripped = self._handle_exception(request, exc)
    ...
```

以后你在 LangGraph 里写任何“接住所有异常”的代码，都请先想想这一条。

不过请留意省略号后面的那一行：记完失败，如果还没到上限，它会把异常原样再抛出去。也就是说，护栏并不会替工具把异常吃掉。这一抛，整轮对话就出错结束了，根本等不到第三次。

所以要分清楚：**返回失败的，可以试三次；抛出异常的，一次就停。** 这也是为什么前面几章反复强调，写工具的时候不要抛异常，要返回一句话。

### 运行时：看表

回到运行时，先加上计时。每一轮有一个总的时间预算，默认是半小时。

不过有一个细节。如果中途需要用户审批，用户去吃了个饭，这段时间该算进去吗？当然不该。所以计时只算程序真正在跑的时间：

```python
# luban/runtime/session.py，run_turn（节选）
segment_start = time.monotonic()
try:
    async with asyncio.timeout(remaining_budget) as timeout_ctx:
        async for mode, chunk in bundle.graph.astream(...):
            ...
finally:
    if remaining_budget is not None:
        remaining_budget = max(0.0, remaining_budget - (time.monotonic() - segment_start))
```

每跑一段，就从预算里扣掉这一段的用时。停下来等人的时候，表也停着。

### 是谁超时了

计时这里，还有一个很容易搞混的地方。

时间到了，Python 会抛出一个超时的异常。接住它，就知道超时了，对吗？

不一定。因为别的地方也可能超时。比如某个工具去访问网络，对方半天没回应，工具自己抛了一个超时。这两个异常长得一模一样。如果不加分辨，就会把“一个网页打不开”，误报成“整轮对话超时了”。

所以接住之后，要回头问一句计时器：是你响的吗？

```python
# luban/runtime/session.py，run_turn（节选）
except TimeoutError as exc:
    if timeout_ctx.expired():
        raise _TurnBudgetTimeoutError(...) from exc   # 是我的表响了
    raise                                             # 不是我的，原样抛出
```

是它响的，就换成一个专门的异常，后面按整轮超时来处理。不是，就原样放走，让它自己的主人去管。

### 运行时：收拾残局

最后是最关键的一步，状态修补。接住各种异常之后，先找一找，哪些工具调用还没有结果：

```python
# luban/runtime/session.py，_repair_interrupted_turn（节选）
for msg in messages:
    if isinstance(msg, AIMessage) and getattr(msg, "tool_calls", None):
        for tc in msg.tool_calls:
            tc_id = str(tc.get("id") or "")
            if tc_id and tc_id not in responded_ids:
                repair_messages.append(ToolMessage(
                    content=f"[Turn aborted ({stop_reason}): tool execution interrupted]",
                    tool_call_id=tc_id, status="error", ...))
repair_messages.append(AIMessage(content=escalation_text, ...))
```

缺了谁的结果，就给谁补一条，说：因为什么原因，中断了。然后再加上一句话，作为模型的回答，告诉用户发生了什么。

你看，这样一来，对话又变得完整了：有请求，有结果，有回答。在接口看来，这就是一段正常的对话。

补好之后，写回检查点。同时别忘了第 4 章说的，还有一份归档，也要一起补上，不然两份数据就对不上了。

最后，运行时照常宣布一轮结束，只是附上了原因：正常完成，熔断，次数用尽，或者超时。对用户来说，刹车不是出错，而是一种结束的方式。

### 取消的时候，怎么保住收尾

修补还有一个特别的场合：用户主动取消。

取消，就是让正在跑的任务停下来。可是修补状态，也是这个任务里的工作，要读数据库，要写数据库。如果用户着急，连按两次取消，第二次很可能正好打断了修补，把残局留在那里。

所以修补要套上一层保护：

```python
# luban/runtime/session.py，run_turn（节选）
except asyncio.CancelledError:
    ...
    cur_state = await asyncio.shield(bundle.graph.aget_state(config))
    if not cur_state.interrupts:
        await asyncio.shield(self._repair_interrupted_turn(...))
    ...
    raise
```

这层保护的意思是：外面再怎么喊停，里面这件事也要做完。

再看中间那个判断：如果对话正停着等审批，就不修补。为什么？因为那不是残局，而是一个好好的暂停。检查点里存着它，框架随时能从这里接着走。要是补上一条“已中断”，这条路就断了。

最后那个“抛出”也不能省。取消的信号，接住处理完，一定要再放出去，不然外面的人会以为任务还在正常进行。

### 每一轮，都留一张小票

还有一件收尾的事，做得最安静。不管这一轮是怎么结束的，都要记上一笔：什么时候开始，跑了多久，用了多少，为什么停。日后想知道“最近是不是变慢了”“熔断是不是变多了”，翻这些小票就行。

要不管怎么结束都记，最容易想到的，是在每一种结束的地方各写一遍。可那张表里有五种，总有一天会漏掉一种。所以它只写在一个地方，就是 `finally`，谁都绕不过去：

```python
# luban/runtime/session.py，run_turn（节选）
finally:
    ...
    try:
        self.session_archive.record_run(run_id, thread_id, stop_reason=stop_reason, ...)
    except Exception as rec_exc:
        logger.warning("Failed to record run telemetry for %s: %s", thread_id, rec_exc)
```

里面又套了一层，记账出错了，只写一行日志。因为用户要的是回答，不能为了一张小票，把饭给打翻了。

记用量的时候，还有个小坑。同一条回复，可能会出现在好几次状态更新里，要是见一次加一次，账就翻倍了。所以要记下每条消息的编号，算过的就不再算。

### 关门之前

最后是整个程序退出的时候。还有任务在跑，先取消它们；然后关掉数据库。

不过数据库只关自己打开的：

```python
# luban/runtime/session.py，close（节选）
if self._owns_archive:
    self.session_archive.close()
```

归档库有时是运行时自己开的，有时是外面开好了递进来的。别人递进来的，别人可能还要用，你关了，人家就出错了。

## 八、跟着一次失控走一遍

```mermaid
sequenceDiagram
    actor U as 用户
    participant R as 运行时
    participant G as 循环护栏
    participant T as 工具
    U->>R: 跑一下测试
    loop 连续三次
        R->>G: 执行命令
        G->>T: 执行
        T-->>G: 退出码 1
        G->>G: 失败次数加一
    end
    G-->>R: 熔断
    R->>R: 补上缺的结果
    R->>R: 留下一句说明
    R-->>U: 同一个工具连续失败三次，请看看
    U->>R: 路径写错了，应该是 tests
    R-->>U: 好的，重新来
```

它执行命令，失败了；又执行，又失败；第三次，还是失败。护栏数到三，抛出熔断。

运行时接住，发现第三次的调用没有结果，补上一条；再留下一句话，说明是哪个工具失败了，失败了几次，最后的错误是什么。

用户回来一看，原来是路径写错了，提醒一句。因为对话里清楚地写着上次为什么停，它接着就能往下做。

屏幕上是这样的：

```text
luban> 跑一下测试
[tool:start] execute(command='python -m pytest test')
[tool:result] execute: ... ERROR: file or directory not found: test ...
[tool:start] execute(command='python -m pytest test')
[tool:result] execute: ... ERROR: file or directory not found: test ...
[tool:start] execute(command='python -m pytest test')
Stopped: tool 'execute' failed 3 consecutive times (...). Please review the error
or provide guidance to continue.
luban> 路径写错了，应该是 tests
好的，改用 tests 目录。
```

从四十遍，变成了三遍；从一声不吭，变成了一句清楚的说明。

以后想改东西：想改失败怎么算，去循环护栏；想改各种上限，去配置；想改停下来之后说什么，去运行时。

## 九、怎么证明它是对的

要验证的不光是“停住了”，更重要的是“还能接着聊”。这个测试写得很完整：

```python
# tests/integration/test_runtime.py（节选）
# test_runtime_circuit_breaker_repairs_state_and_records_run
assert res1.stop_reason == "circuit_breaker"
for m in msgs:
    if isinstance(m, AIMessage) and m.tool_calls:
        for tc in m.tool_calls:
            assert tc["id"] in responded_ids
res2 = await runtime.run_turn("t-cb", "continue after breaker")
assert res2.stop_reason == "completed"
```

它造了一个永远失败的工具。第一轮，果然熔断了。接着，把对话从头到尾检查一遍，每一个工具调用，都有对应的结果，没有悬空的。最后，在同一个会话里再说一句话，正常完成。

```bash
.venv/bin/pytest -q tests/integration/test_runtime.py -k circuit_breaker
```

## 十、它还不完美

第一个，**熔断很容易被绕开**。因为只要有一个工具成功，计数就清零。我试过，让它失败一次、成功一次地交替，跑了十二次都没有触发。而真实的情况里，模型失败之后，往往会先去读个文件看看，读成功了，计数就清零了，然后接着失败。

第二个，**只认工具，不认内容**。它数的是“同一个工具连续失败”，而不是“同一条命令连续失败”。三条不同的命令碰巧都失败了，明明是在认真尝试，也会被熔断。

这两个问题，一个太松，一个太紧，根源是一样的：判断“是不是在原地打转”的标准太粗了。想一个更好的标准，是个很有意思的题目。

第三个，**工具抛一次异常，整轮就没了**。我试过，写一个直接抛异常的工具，只调用一次，整轮对话就报错结束，“连续三次”完全没用上。自己写的工具可以小心避开，从外面接进来的工具，就保证不了了。

## 十一、回头看这一章

这一章表面上在讲刹车，其实讲的是**怎么体面地结束**。

写程序的时候，我们总是想着一切顺利的情况。但一个产品是否可靠，恰恰看它不顺利的时候。出错不可怕，可怕的是出了错，还把现场弄得一团糟，后面的路也断了。

所以，以后每当你写下“出错就停止”的时候，请再多问一句：停下来之后，还接得上吗？

现在，停得住了。可还剩一个麻烦没有解决：聊得太久，装不下了。

下一章，我们来给它腾地方。
