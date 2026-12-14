# 第 3 章　危险的事，先问一声

## 一、一条命令的距离

你让 Luban 清理一下项目里的临时文件。它想了想，准备执行这样一条命令：

```bash
rm -rf build ~/cache
```

看起来没什么问题。波浪号代表你的用户目录，它要删的是里面的 cache。但如果它在波浪号后面多打了一个空格呢？

```bash
rm -rf build ~ /cache
```

多一个空格，意思就变成了：把你的整个用户目录，照片、文档、代码，全部删掉。

上一章我们给了它一双手，还特意提到，有一样工具是虚拟文件系统管不住的，那就是执行命令。模型再聪明，也有犯糊涂的时候；更何况，它读到的网页和文件里，可能还藏着别人故意写的坏主意。

可是又不能不给它这个工具。跑测试、装依赖、提交代码，全靠它。

所以这一章的需求是：**平时让它放手干，危险的时候，先停下来问一声。**

## 二、把需求拆开

这句话里，藏着四个问题。

第一，**什么叫危险？** 总得有个标准。列出文件不危险，删除目录危险，那修改权限呢？强制推送代码呢？

第二，**怎么停下来？** 这个问题比想象的难。Agent 正在循环里跑着，突然要停住，等一个人回答。这个人可能一秒钟就回答，也可能去吃饭了，一小时后才回来。

第三，**没有人可以问，怎么办？** 比如在脚本里自动运行，屏幕前根本没有人。总不能一直等下去。

第四，**问太多了怎么办？** 如果每条命令都问，用户烦了，就会看都不看，一路点同意。那这个功能就等于没有。

验收标准也很明确：危险命令在得到同意之前，绝不会执行；没人的时候，默认拒绝；同意过的，不重复问；还有，派出去的子代理，不能绕开这套约束。

## 三、什么时候该停

先看第二个问题，怎么停下来。这里有几种思路。

最简单的，是在执行命令的工具里，直接等待用户输入。终端里这样能用。可网页怎么办？网页的用户在浏览器那一头，程序不能干等着他。而且万一程序重启了，这个等待就没了。

更好的办法，是真的停下来。把现在的状态存到数据库里，程序该干嘛干嘛去。等用户回答了，再把状态取出来，从停下的地方继续跑，哪怕隔了一小时也没有关系。

LangGraph 提供的中断，做的就是这件事。它之所以能做到，靠的正是第 1 章说的检查点：对话的状态一直存在外面，所以随时能停，随时能续，连程序重启都不怕。（重启后再接着审批，Luban 目前还没有接上，这一章的最后会说。）

LangChain 在这个基础上，又提供了一个现成的审批中间件：告诉它哪些工具要审批，它就会在执行之前中断。我们要做的，是告诉它什么情况下才算要审批。

再看第三个问题，没有人的时候。既然没人可问，就不用停了，直接拒绝。可这里要注意，拒绝不等于报错。如果抛出异常，整个任务就中断了。更好的做法是告诉模型：这条命令被拒绝了，原因是什么。它也许能想出更安全的办法，继续干活。

所以，Luban 有三种模式：

- **询问**：危险的停下来问，这是终端的默认。
- **拦截**：危险的直接拒绝，网页版启动时用的就是它。
- **放行**：全都不问，你得清楚自己在做什么。

## 四、划分模块

用老办法，问三个问题。

谁会用到“判断危不危险”？询问模式要用，拦截模式要用，给用户展示原因也要用。所以它必须独立出来，放在领域层，叫**危险命令检测器**。

但光知道危险还不够。同样一条危险命令，用户如果已经点过“一直允许”，就不该再问。所以在检测器上面，还要有一个做决定的，它综合考虑当前模式、用户允许过什么，最后得出结论。这叫**审批策略**。

接下来，谁来触发？执行命令之前，每次都必须检查，所以是中间件。询问模式用框架现成的审批中间件，拦截模式我们自己写一个。

最后，停下来之后，谁去问用户？是运行时。它负责跑一轮对话，发现停住了，就去问，问到了再继续。

```mermaid
flowchart TD
    subgraph D["领域层"]
        P["审批策略<br/>该不该放行"] --> X["危险命令检测器<br/>危不危险"]
    end
    subgraph I["接入层"]
        H["审批中间件（框架自带）<br/>询问模式：停下来"]
        C["命令拦截中间件<br/>拦截模式：直接拒绝"]
    end
    R["运行时<br/>去问用户，再继续"]
    H --> P
    C --> P
    R -. 发现停住了 .-> H
    R -- 记下允许过的命令 --> P
```

```text
luban/
├── security/command_detector.py    危险命令检测器
├── security/approval.py            审批策略
├── middleware/command_deny.py      命令拦截中间件
└── runtime/_state_ops.py           运行时的审批处理
```

## 五、详细设计：要写哪些类和函数

先把验收标准，落到具体的函数上。

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 认得出危险命令 | `DangerousCommandDetector.detect()` | 命令 → 命中的规则列表 |
| 同意过的不再问 | `ApprovalPolicy.is_allowed()` | 命令、会话 → 放不放行 |
| 没同意就不执行 | `ApprovalPolicy.should_interrupt()` | 工具调用 → 停不停 |
| 拦截模式直接拒绝 | `CommandDenyMiddleware.wrap_tool_call()` | 工具调用 → 结果，或拒绝消息 |
| 没人时默认拒绝 | `_decide_hitl_payload()` | 待审批的动作 → 一组决定 |
| 停下后能接着跑 | `resolve_hitl_interrupts()` | 中断 → 恢复指令 |
| 子代理绕不开 | 把同一个审批策略交给子代理 | 见第 9 章 |

```mermaid
classDiagram
    class DangerousCommandDetector {
        +detect(command) DangerMatch列表
    }
    class DangerMatch {
        +category
        +pattern_key
        +reason
    }
    class ApprovalPolicy {
        +approval_mode
        -_session_patterns
        -_permanent_patterns
        +is_allowed(command, session_id) bool
        +should_interrupt(request) bool
        +approve_for_session(cmd, session_id)
        +approve_permanently(pattern)
        +to_interrupt_on()
    }
    class CommandDenyMiddleware {
        -_maybe_refuse(request)
        +wrap_tool_call(request, handler)
    }
    class PendingApproval {
        +kind
        +command
    }
    ApprovalPolicy --> DangerousCommandDetector : 问它危不危险
    DangerousCommandDetector ..> DangerMatch
    CommandDenyMiddleware --> ApprovalPolicy : 问它放不放行
```

这里有个设计上的取舍值得说说：为什么检测器返回的是一组命中的规则，而不是简单的“是”或“否”？

因为有两个使用者。审批策略只想知道危不危险，列表空不空就够了；可是界面还要告诉用户为什么危险。如果只返回是或否，界面就得自己再判断一遍。所以，返回更丰富的那一个，简单的用法自然也能满足。

### 类一：DangerousCommandDetector

1. 检查前必须先归一化。
2. 一条命令可能同时命中好几条，全部返回，不能只返回第一条。
3. 它没有任何状态，同样的命令，永远得到同样的结果。
4. 它不知道什么是模式、什么是会话，这些不归它管。

### 类二：ApprovalPolicy

它有三个内部状态：当前的模式，会话允许名单，永久允许名单。对方法的要求：

1. `is_allowed`：回答放不放行。依次看模式、永久名单、会话名单，最后才问检测器。
2. `should_interrupt`：给框架用。只有询问模式才可能返回“停”。
3. `approve_for_session`：只改内存，会话之间不能串。
4. `approve_permanently`：改内存，也改文件，但只动文件里这一项。
5. `copy_runtime_approvals_from`：换 Agent 时，把用户同意过的带过来。

### 类三：CommandDenyMiddleware

1. 只管执行命令这一个工具，其他的直接放过。
2. 放行的，原样交给下一环。
3. 拒绝的，不调用下一环，返回一条错误消息。
4. 消息必须带上原来的调用编号，否则对不上号。
5. 同步、异步两个入口，用同一套判断。

### 函数组：处理中断

要处理中断，需要三个函数，各管一段：

```python
# luban/runtime/_state_ops.py（只看签名）
async def resolve_hitl_interrupts(interrupts, *, on_event, approval_handler
) -> tuple[Command[Any], list[PendingApproval]]: ...

async def _decide_hitl_payload(hitl_payload, pending_approvals, *, on_event, approval_handler
) -> dict[str, Any]: ...

async def apply_pending_approvals(approval_policy, pending_approvals, thread_id, *, on_event
) -> None: ...
```

第一个是总管，收到一个或几个中断，拼成一条恢复指令。第二个处理一张单子，逐条问用户。第三个把“以后都允许”记进名单。

为什么第三个要单独拿出来，不在第二个里顺手做掉？这正是后面要讲的那个“藏得很深的问题”。这里先记住要求：问的时候只登记，等恢复执行之后，才能生效。

## 六、逐个模块，从设计到实现

### 危险命令检测器：一份黑名单

怎么判断一条命令危不危险？可以请另一个模型来判断，但每条命令都要多花一次钱，多等几秒，而且模型自己也会被骗。Luban 选择了最朴素的办法：列一份清单，用规则去匹配。

这份清单分成几类：删除文件，把网上的脚本直接拿来执行，破坏磁盘，乱改权限，破坏代码仓库，读取密钥，还有关机之类的系统操作。

每条规则不只写怎么匹配，还要写清楚原因，因为这个原因要给用户看，他才知道为什么被拦：

```python
# luban/security/command_detector.py（节选）
@dataclass(frozen=True, slots=True)
class _CommandRule:
    category: str        # 属于哪一类
    pattern_key: str     # 规则的名字
    reason: str          # 为什么危险
    pattern: re.Pattern[str]
```

不过在匹配之前，有一步必须先做。命令里可能混进了看不见的字符，或者全角的字母，人眼看着一样，规则却认不出来。所以先要把命令洗干净：

```python
# luban/security/command_detector.py（节选）
def normalize_command(command: str) -> str:
    text = unicodedata.normalize("NFKC", command)
    text = _INVISIBLE_CHARS_RE.sub("", text)
    text = _LINE_CONTINUATION_RE.sub("", text)
    return _WHITESPACE_RE.sub(" ", text).strip()
```

统一字符的写法，去掉看不见的字符，把断开的行接起来，再合并多余的空格。先归一化，再匹配，这是所有基于规则的检查都该有的一步。

洗干净之后，就拿清单一条条地比，比中的全部记下来：

```python
# luban/security/command_detector.py（节选）
class DangerousCommandDetector:
    def detect(self, command: str) -> list[DangerMatch]:
        normalized = normalize_command(command)          # ①
        if not normalized:
            return []
        matches: list[DangerMatch] = []
        for rule in _COMMAND_RULES:                      # ② 逐条匹配，不提前退出
            if rule.pattern.search(normalized):
                matches.append(
                    DangerMatch(category=rule.category, pattern_key=rule.pattern_key, reason=rule.reason)
                )
        return matches
```

整个类只有这一个方法，一句话就能说清楚它干什么。

### 一条规则是怎么长出来的

黑名单听起来简单，一条规则不就是一个关键词吗？我们来写一条试试，就写最出名的那个，强制删除目录。

第一版，看命令里有没有“rm -rf”这几个字。

马上就有人绕过去了：写成“rm -fr”，字母换个顺序，效果一样。

第二版，把两种顺序都算上。又有人写成“rm -r -f”，两个选项拆开。还有人写全称，“rm --recursive --force”。

第三版，把拆开的、全称的也算上。这回又有人把选项放到最后，“rm build -rf”，照样能执行。

第四版，允许选项前面有别的内容。这下总行了吧？结果误伤了好人。有人执行的是：“rm 某个文件，然后 grep -rf”。前半句只是删一个普通文件，后半句是搜索，合起来却被当成了强制删除。

所以还要加一个限制：往后找的时候，不能跨过命令的分界，遇到分号、管道、“并且”，就得停下：

```python
# luban/security/command_detector.py，rm_rf 规则（节选）
re.compile(
    r"\brm\s+(?:[^\n;&|]*\s)?"      # rm 后面可以有别的参数，但不能跨过 ; & |
    r"(?:-[a-zA-Z]*[rR][a-zA-Z]*f[a-zA-Z]*"     # -rf
    r"|-[a-zA-Z]*f[a-zA-Z]*[rR][a-zA-Z]*"       # -fr
    ...                                          # 拆开写的、写全称的
)
```

你看，一条规则，是被一次次绕过、一次次误伤，磨出来的。写这类规则，永远有两个方向要同时盯着：该拦的拦住了吗，不该拦的放过了吗？只盯一边，规则就会越写越偏。

所以，如果你以后要加规则，请至少准备两组例子：一组是必须拦住的各种写法，一组是长得很像、但必须放行的。

### 先洗干净，到底防的是什么

刚才说匹配之前要先归一化，我们来看看它具体防住了什么。

有一种写法，用的是全角字母，“ｒｍ”，看着像，但在程序眼里是完全不同的字符。有一种写法，在 r 和 m 之间塞进一个零宽字符，屏幕上什么也看不出来。还有一种，把一条命令用反斜杠断成两行。

三种写法，规则都认不出来。而归一化的三步，正好一一对应：统一字符写法，对付全角；去掉隐形字符，对付零宽；接上断行，对付换行。

这里有一个很容易犯的错：检查的时候用洗干净的命令，这没问题；但执行的、展示给用户看的，仍然应该是原来那一条。不能悄悄替用户改命令，否则他点头同意的，和真正执行的，就不是同一个东西了。

### 审批策略：最后由它拍板

检测器只回答“危不危险”，审批策略回答的是“放不放行”。把要考虑的因素列出来，按顺序问一遍就行了：

```python
# luban/security/approval.py，ApprovalPolicy.is_allowed（节选）
if self.yolo_mode or self.approval_mode == "auto_allow":
    return True                                          # 用户说了全放行
normalized = normalize_command(command)
if _matches_patterns(command, normalized, self._permanent_patterns):
    return True                                          # 永久允许过
session_list = self._session_patterns.get(session_id, ())
if session_list and _matches_patterns(command, normalized, session_list):
    return True                                          # 这个会话里允许过
return not self.is_dangerous(command)                    # 最后看危不危险
```

用户要是说了全部放行，就放行。以前永久允许过，放行。在这个会话里允许过，放行。都没有，才去看它危不危险。

这里有两份允许名单。会话里的那份，只存在内存里，会话之间互不相通。永久的那份，会写进配置文件。

允许名单支持通配符，这就带来一个陷阱。假设用户永久允许了“git push 星号”，意思是所有的推送都行。那么，有人写一条“git push，然后删掉所有文件”，它是不是也匹配上了？

是的，星号什么都能匹配。所以匹配之后还要多查一步：命令里有没有连接符，比如“并且”、“分号”、“管道”这些。如果命令里有，而用户允许的模式里没有，那就不算数：

```python
# luban/security/approval.py，_matches_patterns（节选）
if fnmatch.fnmatchcase(stripped, pattern) or fnmatch.fnmatchcase(normalized, pattern):
    pattern_ops = _SHELL_CONTROL_RE.findall(pattern)
    if stripped_ops == pattern_ops and normalized_ops == pattern_ops:
        return True
```

用户允许的是一条命令，不能让别的命令搭着它溜进来。

### “永久允许”要写到哪里

用户点了“永久允许”，这条命令就要写进配置文件。怎么写？

最顺手的写法，是把内存里的配置对象直接存盘。可是这样有个隐患。

内存里的配置，未必和文件里的一样。比如网页版启动的时候，临时把模式改成了“拦截”；又比如用户刚用斜杠命令临时换了模型。这些都是这一次的设置，只活在内存里。如果把内存里的整个配置存下去，这些临时的东西，就会变成永久的。用户只是点了一个允许，下次启动，却发现模型变了。

所以正确的做法，是先重新读一遍文件，只在里面加上这一条，再存回去：

```python
# luban/security/approval.py，approve_permanently（节选）
if self.paths is not None:
    persisted = load_config(self.paths)
    if cleaned not in persisted.security.allowed_command_patterns:
        persisted.security.allowed_command_patterns.append(cleaned)
        save_config(self.paths, persisted)
```

### 策略怎么知道是哪个会话

允许名单是按会话分的，那么审批策略被问到的时候，它得知道现在是哪个会话。可它是领域层的模块，不认识什么会话。

好在框架在询问的时候，会附上一份运行信息，会话编号就在里面。问题是，它在里面的位置并不固定，不同的版本、不同的场合，可能放在不同的地方。

于是就有了一个看起来很啰嗦的函数，挨个地方去找，找到为止：先看配置里有没有，再看上下文里有没有，再看运行信息本身，最后看执行信息。都找不到，就返回空。

这样的代码谈不上优雅，但它有一个重要的性质：找不到的时候，会话编号是空的，空编号的允许名单里什么都没有，于是结论就是需要审批。也就是说，哪怕它判断错了，也是错在安全的那一边。

设计安全相关的代码，可以常常这样问自己：要是这一步出了错，它会往哪边倒？

### 询问模式：把策略交给框架

询问模式要做的很少。框架的审批中间件已经会停下来，我们只要告诉它三件事：哪个工具、什么时候停、停下来说什么。

```python
# luban/security/approval.py，ApprovalPolicy.to_interrupt_on（节选）
if self.yolo_mode or self.approval_mode != "prompt":
    return None
return {
    "execute": InterruptOnConfig(
        allowed_decisions=["approve", "edit", "reject"],
        when=self.should_interrupt,
        description=self.describe_command,
    )
}
```

工具是执行命令；什么时候停，由审批策略决定；停下来说什么，也由它提供，里面写着命令和危险的原因。

“什么时候停”这一项，代码是这样：

```python
# luban/security/approval.py，should_interrupt（节选）
if self.yolo_mode or self.approval_mode != "prompt":     # ② 不是询问模式，不归我管
    return False
command = _extract_command(request.tool_call)
session_id = _extract_session_id(request.runtime)
return not self.is_allowed(command, session_id=session_id)
```

你看，停不停，就是“放不放行”反过来。两个中间件，一个问停不停，一个问放不放行，问的其实是同一个判断。这样，两种模式绝不会出现标准不一致的情况。

不是询问模式，就返回空，框架便不会安装审批中间件。

### 拦截模式：客气地拒绝

拦截模式就要自己写了。它应该插在哪个时机？第 5 章会讲到中间件的几个时机，这里要用的是另一个：执行工具的时候。每次要执行工具，都会先经过它，由它决定要不要继续。

```python
# luban/middleware/command_deny.py，wrap_tool_call（简化）
def wrap_tool_call(self, request, handler):
    refusal = self._maybe_refuse(request)
    if refusal is not None:
        return refusal
    return handler(request)
```

检查之后没有问题，就调用 handler，真正去执行。有问题，就不调用它，直接返回一条消息。

这条消息很关键：

```python
# luban/middleware/command_deny.py，_maybe_refuse（节选）
return ToolMessage(
    content=f"Command execution denied by policy (deny_dangerous): {payload}",
    name="execute",
    tool_call_id=str(request.tool_call.get("id") or ""),
    status="error",
)
```

它伪装成工具的执行结果，告诉模型：被拒绝了，原因如下。模型以为自己执行了工具，拿到了一个失败的结果，自然就会想别的办法。对话没有中断，任务还能继续。

### 运行时：去问，然后继续

最后看运行时。在第 1 章里，它跑一轮对话，跑完就结束。现在要加一步：跑完之后，先看看是不是真的跑完了，还是中途停下来了。

```mermaid
flowchart TD
    A["跑"] --> B{"是停住了，<br/>还是跑完了"}
    B -- 跑完了 --> C["结束"]
    B -- 停住了 --> D["问用户"] --> E["带着答案继续"] --> A
```

写成代码，就是在外面套一个循环：

```python
# luban/runtime/session.py，run_turn（大幅简化）
while True:
    async for mode, chunk in bundle.graph.astream(stream_input, config=config, ...):
        ...
    state = await bundle.graph.aget_state(config)
    if not state.interrupts:
        break                                    # 真的跑完了
    stream_input, pending_approvals = await resolve_hitl_interrupts(
        state.interrupts, on_event=on_event, approval_handler=approval_handler,
    )
```

停住了，就去问用户，把用户的答案当作下一次的输入，再跑一次。因为状态都存在检查点里，它会从停下的地方接着往下走。

怎么问用户，运行时不关心，它只管调用入口层交给它的一个函数，叫审批处理器。终端交来的是在屏幕上提问的函数。那如果入口层什么都没交呢？比如在脚本里单次运行。

```python
# luban/runtime/_state_ops.py，_decide_hitl_payload（节选）
if approval_handler is None:
    decision = ApprovalDecision(
        decision="reject",
        reason="Command execution denied: no approval handler configured.",
    )
```

没人可问，就当作拒绝。这是安全设计里的一条铁律：**拿不准的时候，选更安全的那个。**

### 一次停下来，可能要问好几个问题

刚才的讲法，是一次只停一条命令。但模型可以一口气要求执行好几条，比如同时删两个目录。这时候会发生什么？

框架会把它们打包，一次停下来，交给你一张单子，上面列着所有要审批的动作。你必须按顺序逐个回答，一个都不能少，也不能乱，因为它是按位置来对应的：第一个答案给第一条命令，第二个答案给第二条。

所以运行时拿到单子以后，是一个循环：

```python
# luban/runtime/_state_ops.py，_decide_hitl_payload（大幅简化）
for idx, action_req in enumerate(action_requests):
    req = ApprovalRequired(command=command, description=..., action_index=idx)
    decision = await approval_handler(req)
    if decision.decision == "approve":
        decisions.append({"type": "approve"})
    elif decision.decision == "edit":
        edited_args = {**action_args, "command": decision.edited_command}
        decisions.append({"type": "edit", "edited_action": {"name": action_name, "args": edited_args}})
    else:
        decisions.append({"type": "reject", "message": decision.reason or "Rejected by user."})
```

这里有一个翻译的动作。在用户眼里，选择有五种：同意一次、这个会话都同意、永远同意、修改、拒绝。可框架只认三种：同意、修改、拒绝。所以前三种，交给框架的都是“同意”，至于“以后还要不要问”，是我们自己记在心里的事。

还有更复杂一点的情况。前面说的是一个代理停下来。如果主代理同时派出两个子代理，两个都停住了，就会有两张单子。这时候不能按位置对应了，要用每张单子的编号，把答案装进一个字典里，一起交回去：

```python
# luban/runtime/_state_ops.py，resolve_hitl_interrupts（节选）
resume_map: dict[str, Any] = {}
for intr in interrupts:
    ...
    resume_map[intr.id] = await _decide_hitl_payload(payload, pending_approvals, ...)
return Command(resume=resume_map), pending_approvals
```

一张单子按位置，多张单子按编号。搞混了，就会把给甲的答案交给乙。

### 一个藏得很深的问题

还有一个细节值得讲讲。用户点了“这个会话都允许”，什么时候把它记进允许名单？

直觉上，点完就记。但这样会出错。

原因在于 LangGraph 恢复运行的方式：它并不是从停住的那一行接着走，而是**把停住的那一步从头再执行一遍**。也就是说，审批中间件会重新问一次审批策略：这条命令要不要停？

如果用户一点同意，我们就记下来了，策略这回就会说：不用停。可中间件手里，正拿着用户的答案等着用呢，结果前后对不上，就乱套了。

所以要等一等。先把“待会儿要记”写在一张便条上，等那一步真正执行完了，再往名单里记。这就是刚才代码里那个待处理列表的用处。

这种问题，光看功能是想不到的。用了“暂停再恢复”这样的机制，就要时刻记得：恢复，往往意味着重来一遍。

## 七、跟着一条危险的命令走一遍

现在把所有模块串起来。用户说：把 build 目录删了。

```mermaid
sequenceDiagram
    actor U as 用户
    participant R as 运行时
    participant H as 审批中间件
    participant P as 审批策略
    U->>R: 把 build 目录删了
    R->>H: 模型要执行 rm -rf build
    H->>P: 要停下来吗
    P->>P: 没允许过，命中黑名单
    P-->>H: 要停
    Note over H: 状态存入检查点，停住
    R->>U: 这条命令会递归删除，同意吗
    U->>R: 同意
    R->>H: 带着答案继续
    H->>H: 执行命令
    R-->>U: 已经删好了
```

模型想执行删除命令。审批中间件在执行之前，先问审批策略。策略一查，没有允许过，又命中了黑名单，于是说：停。

状态存进数据库，Agent 停住了。运行时发现它停了，就把命令和原因交给用户看。用户点了同意，运行时带着答案继续跑，命令才真正执行。

在终端里，是这个样子。先拒绝一次，再同意一次：

```text
luban> 把 build 目录删了
[tool:start] execute(command='rm -rf build')
Approval required: rm -rf build
  - [recursive_delete:rm_rf] Recursive forced file deletion (`rm -rf` / `rm -fr`).
Options: [y] allow / [s] session / [a] permanent / [n] deny / [e] edit
Approve? [y/s/a/n/e]: n
[tool:result] execute: User rejected the tool call for `execute` with reason: Denied by user.
好的，不删了。

luban> 还是删吧
...
Approve? [y/s/a/n/e]: y
[tool:result] execute: <no output> [Command succeeded with exit code 0]
删好了。
```

以后想改东西：想增加一种危险命令，去检测器加一条规则；想改放行的逻辑，去审批策略；想换一种提问的方式，去入口层。

## 八、怎么证明它是对的

验证安全功能，要反过来想：不是证明它拦住了，而是证明危险的事真的没有发生。

```python
# tests/integration/test_agent_e2e.py（节选）
# test_e2e_hitl_dangerous_execute_interrupt_and_resume
assert safe_state.interrupts == ()
assert len(interrupted_state.interrupts) == 1
assert not deleted
assert deny_state.interrupts == ()
assert "denied" in str(tool_msgs[0].content).lower()
```

这个测试分了三步。先执行一条安全的命令，没有停。再执行一条删除命令，停住了，用户拒绝，检查一下，目录还在。最后换成拦截模式，执行同样的命令，没有停，但收到了拒绝的消息，目录依然还在。

```bash
.venv/bin/pytest -q tests/integration/test_agent_e2e.py -k hitl_dangerous
```

## 九、它还不完美

第一个，也是黑名单的通病：**总有漏网之鱼**。我试过，删除目录时如果不加强制选项，就不会被拦。在当前目录里查找并删除所有文件，也不会被拦。用一行脚本来删，同样拦不住。坏的写法是列不完的，所以这套机制能防住无心之失，却防不住刻意绕过。真正可靠的，还是把命令放进沙箱里执行。

第二个，**网页版不能审批**。它启动时是拦截模式，遇到危险命令一律拒绝。设置页里可以改成全部放行，可那又太松了。要么全拦，要么全放，偏偏缺了中间那一档：停下来问一问。项目的路线图里已经列了这一项。

第三个，**停下来等审批的时候，不能关程序**。我试过，命令正等着点头，退出再打开，说下一句话，它不会再问，那条命令直接作废。状态其实好好地存在检查点里，缺的只是一个“回来先看看有没有没批完的”的动作。

## 十、回头看这一章

这一章最重要的，不是那份黑名单，而是两个想法。

一个是**能停、能等、能接着跑**。很多人以为人工审批就是弹个窗，其实难的是弹窗之前的“停住”，和之后的“接上”。有了检查点，这件事才变得简单。

另一个是**默认走安全的那条路**。没人回答，当拒绝；拿不准，先停下。

说到检查点，我们已经第二次靠它解决问题了。它既然能把状态存下来，那么关掉电脑，明天再接着聊，是不是也顺理成章？甚至，能不能让时间倒流，撤销上一步？下一章，我们把它的本事全用出来。
