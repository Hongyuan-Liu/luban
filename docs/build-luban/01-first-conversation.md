# 第 1 章　让它开口说话

## 一、几行代码就够了吗

蓝图上的第一个需求，是能对话。用 DeepAgents 来做，大概只要几行：

```python
# 示意代码：最直接的做法
agent = create_deep_agent(model="openai:gpt-4o")
result = agent.invoke({"messages": [{"role": "user", "content": "你好"}]})
print(result["messages"][-1].content)
```

运行一下，它说：你好，有什么可以帮你？

收工了吗？我们把它交给一个真正的用户试试。

他没有配置过密钥，也就是调用大模型服务用的 API Key，程序一启动就崩了，满屏报错，他不知道该干什么。配好之后，他问了一个复杂的问题，屏幕上半分钟没有动静，他以为卡死了。后来他想换一个模型，得改代码，重启。再后来，你想给它加一个网页，发现这几行代码和终端的打印写在了一起，根本拆不开。

几行代码能让它说话，但没法让人用。这一章，我们把这几行代码，变成一个产品的地基。

## 二、把“能对话”拆开

刚才那个用户遇到的麻烦，其实就是四个具体的问题。

**没有密钥怎么办？** 一个新用户，装好之后的第一次启动，一定是没有密钥的。这时候应该能启动，然后告诉他怎么配置，而不是崩溃。

**等待的时候怎么办？** 不能让用户干等，回答要一边生成一边显示，用了什么工具也要让他看见。

**换模型怎么办？** 说换就换，不用重启，聊到一半的对话也不能丢。

**有好几个界面怎么办？** 终端和网页都要能用，而且不能把对话的逻辑写两遍。

这四个问题解决了，就算做好了：没密钥也能启动；回答能实时显示；换模型不丢对话；新加一个界面，不用改核心代码。

## 三、最重要的一个决定

这四个问题里，哪一个最影响整体结构？我们来看“换模型”。

Agent 一旦创建出来，模型、工具、中间件就都固定在里面了。想换模型，怎么办？

第一种办法，是钻进去改，把里面的模型拿出来换掉。但 Agent 编译好之后是一个整体，模型的信息散落在好几个地方：主循环里有，子代理里有，负责压缩上下文的中间件里也有。漏改一处，就会出现主代理用新模型、子代理还在用旧模型的怪事。

第二种办法，干脆不改，**重新造一个**。用新的配置，从头组装一个新 Agent，把旧的扔掉。

听起来很浪费，其实组装一次很快。真正的问题是：旧的扔了，聊到一半的对话不也跟着没了？

这就要看，对话存在哪里。如果存在 Agent 身上，扔掉它就丢了。但如果对话存在外面呢？LangGraph 正好有这样一个东西，叫检查点，它把每个会话的状态存进数据库。Agent 自己什么都不存，用到的时候，凭会话编号去取。

于是事情就变得很漂亮：**Agent 是可以随时扔掉的，对话是一直留着的。** 换模型，就是造一个新的 Agent，接上同一个数据库，对话从原来的地方继续。

这个决定，直接带来了 Luban 最核心的一条分界线。既然 Agent 可以反复造，就应该有一个专门负责造的地方，叫**装配层**。而在造来造去的过程中，总得有个东西一直都在，管着当前用的是哪个 Agent，该用哪个会话，这就是**运行时**。

一个只管造，一个只管用。后面几乎所有的热切换，换模型、换目录、改安全设置，用的都是这同一个办法。

## 四、划分模块

沿着这条分界线，用老办法问三个问题，模块就出来了。

谁会用到配置？所有人。所以单独放在最底层，叫**配置模块**。

谁会用到模型？装配的时候要用。根据配置创建模型、处理没密钥的情况，这些事情自成一体，叫**模型模块**。

在哪里组装？**装配工厂**。

谁来触发一轮对话？终端、网页，都要。所以对话的流程放在**运行时**里，它们都来调用它。

最后还有一个问题：运行时怎么把进展告诉界面？总不能让运行时直接往屏幕上打印，网页可没有屏幕。我们需要一种双方都懂的语言，这就是**事件**。

```mermaid
flowchart TD
    C["终端"] -- 用户的话 --> R["运行时"]
    W["网页"] -- 用户的话 --> R
    R -. 事件 .-> C
    R -. 事件 .-> W
    R -- 请造一个 Agent --> F["装配工厂"]
    F --> M["模型模块"]
    F --> G["配置模块"]
    R <-- 会话状态 --> D[("检查点数据库")]
```

对应到代码：

```text
luban/
├── config/             配置模块：路径、配置项、密钥、服务商
├── agent/models.py     模型模块：根据配置创建模型
├── agent/factory.py    装配工厂：造 Agent
├── runtime/events.py   事件：运行时和界面之间的语言
├── runtime/session.py  运行时：跑完一轮对话
└── cli/app.py          终端入口
```

## 五、详细设计：要写哪些类和函数

模块是一块块的地盘，真正要写的，是地盘上的类和函数。怎么从模块走到函数？办法是回头看验收标准：每一条标准，都得有一个函数为它负责。

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 没密钥也能启动 | `create_chat_model()` | 模型配置 → 真模型，或替身 |
| 填好密钥不用重启 | `AgentSessionRuntime._ensure_model_configured()` | 无 → 换上可用的 Agent，或报错 |
| 回答实时显示 | `AgentSessionRuntime.run_turn()` | 会话编号、用户的话 → 一串事件 |
| 换模型不丢对话 | `AgentSessionRuntime.update_model_config()` | 新的模型配置 → 换上新的 Agent |
| 加界面不改核心 | `on_event` 回调 | 事件 → 由界面决定怎么显示 |

这几个函数之间，还要有东西来传递。工厂造出来的一包零件，需要一个类来装；模型没配好，需要一个替身类；界面和运行时之间，需要一组事件类。合起来，这一章要写的就是这些：

```mermaid
classDiagram
    class AgentSessionRuntime {
        +bundle
        +checkpointer
        +run_turn(thread_id, user_input, on_event)
        +update_model_config(model_config)
        +set_workspace(workspace_dir)
        +cancel_turn(thread_id)
        -_build_bundle(config, model_override)
        -_ensure_model_configured()
    }
    class LubanAgentBundle {
        +graph
        +memory_store
        +approval_policy
        +model_configured
    }
    class UnconfiguredChatModel {
        +reason
        +bind_tools(tools)
        -_generate(messages)
    }
    class RuntimeEvent {
        TextDelta
        ToolCallStart
        TurnCompleted
    }
    AgentSessionRuntime --> LubanAgentBundle : 持有，可随时替换
    AgentSessionRuntime ..> RuntimeEvent : 发出
    LubanAgentBundle ..> UnconfiguredChatModel : 没密钥时使用
```

动手之前，把每个函数的要求写清楚。这一步叫定契约，函数还没写，就先说好它必须做到什么。

### 函数一：create_chat_model

```python
# luban/agent/models.py
def create_chat_model(
    config: ModelConfig, *, model_override: str | None = None, allow_unconfigured: bool = False,
) -> BaseChatModel: ...
```

对它的要求有四条：

1. 模型名是空的，立刻报错，不要拖到发请求的时候。
2. 缺密钥，并且调用者说了“允许”，就返回替身；没说允许，照常报错。
3. 不是缺密钥的错误，一律原样抛出。比如少装了依赖，不能也当成缺密钥糊弄过去。
4. 某一个备用模型缺密钥，跳过它就行，不能连累主模型。

第二条里那个开关，为什么需要？因为有两种场合。程序启动时，缺密钥很正常，要宽容；用户主动切换模型时，缺密钥就该当场告诉他，要严格。同一个函数，宽严由调用的人决定。

### 函数二：_ensure_model_configured

每一轮开始前都会调用它。要求是：

1. 已经配好了，马上返回，不能拖慢每一轮。
2. 没配好，就重新读一次密钥文件，用户可能刚刚填好。
3. 重新造 Agent，造成功了就换上。
4. 还是缺密钥，再看看有没有别的服务商是配好的，有就用它。
5. 都不行，抛出那个专门的错误，带上给用户看的说明。

### 函数三：run_turn

这是整个系统里最重要的函数，它的要求也最多：

1. 开始前确保模型可用。
2. 整一轮只认一个 Agent，中途换模型不受影响。
3. 登记自己，让别人能取消；结束时注销，而且只注销自己。
4. 文字一到就发事件；工具调用要等拼完整再发；同一件事不重复发。
5. 停下来等审批的，问完要能接着跑。（第 3 章）
6. 无论怎么结束，都要给出停止的原因。（第 7 章）

这六条里，前四条在这一章实现，后两条先留好位置。一个函数承担六条要求，是不是太多了？确实多，它是整个运行时里最长的函数。将来如果要重构运行时，就应该从它开始拆。

## 六、逐个模块，从设计到实现

### 配置模块：什么东西该写在哪里

配置里有两类东西，脾气完全不同。一类是行为，比如用哪个模型、记忆上限多少，可以随便给人看。另一类是密钥，绝不能泄露。

如果混在一个文件里，哪天你把配置发给同事参考，密钥也就送出去了。所以从一开始就要分开：行为写在一个文件里，密钥写在另一个文件里。光靠自觉还不够，万一有人顺手把密钥写进了配置怎么办？那就让程序拒绝：

```python
# luban/config/loader.py，_validate_non_secret_key（节选）
for part in parts:
    lower = part.lower()
    if not lower.endswith("_env") and any(tok in lower for tok in _SECRET_KEY_TOKENS):
        raise ValueError(...)   # 拒绝写入，提示改用 .env
```

配置项的名字里只要带有密钥、口令这类字样，用命令写入时就直接报错。但有一个例外：以 env 结尾的可以。因为那里写的不是密钥本身，而是密钥在环境变量里的名字。这样，配置里只说“密钥放在哪里”，从来不说“密钥是什么”。

密钥文件也要守好。`set_env_secret` 写它的时候，会顺手把权限设成只有你自己能读写。新密钥写进文件以后，还会同时放进当前的环境变量，所以刚填完就能用，不必重启。

### 配置里都有什么

密钥分出去了，剩下的就都是行为。它们按功能分组，每一组对应后面的一块本事：

| 配置组 | 管什么 | 默认值里要紧的 |
|---|---|---|
| `model` | 用哪个模型，备用是谁 | `openai:gpt-4o` |
| `context` | 项目规矩最长多少，何时压缩 | 用到一半就压缩 |
| `memory` | 记忆上限，多久提醒一次 | 2200 字和 1375 字 |
| `skills` | 额外的技能目录，禁用哪些 | 写入前要扫描 |
| `security` | 审批模式，永久允许的命令 | 先问再做 |
| `toolsets` | 开哪些工具组，要不要子代理 | 只开学习组 |
| `gateway` | 网页监听的地址和端口 | 只听本机 |
| `mcp_servers` | 接哪些外部服务 | 一个也没有 |
| `loop` | 最多跑多少步、多久 | 50 步，30 分钟 |

还有一项不属于任何一组，`shell_timeout`，一条命令最多跑多久，默认两分钟。

除了密钥，一个都不填也能跑起来。每一项都有默认值，配置文件里只需要写你想改的。

改的时候要小心一件事：把“最多跑多少步”写成了一段文字，怎么办？如果照存不误，下次启动才会炸，那时你早忘了改过什么。所以要在存之前就查：

```python
# luban/config/loader.py，set_config_value（节选）
target_dict[leaf] = value
updated = LubanConfig.model_validate(data)   # 先整份检查一遍
save_config(paths, updated)                  # 通过了，才写进文件
```

注意，它检查的是改完之后的整份配置，而不只是改动的那一项。不合格，就当场报错，文件一个字都不会动。

### 模型模块：没有密钥，先用替身

接下来是没有密钥的问题。难点在于，造 Agent 的时候就必须有一个模型，可是没有密钥，模型就造不出来。

一种办法是处处判断：有模型怎么样，没模型又怎么样。这样每个用到模型的地方都要多写一段，很快就乱了。

Luban 的办法，是造一个**替身**。它长得和真模型一模一样，能参与组装，但不会说话，一旦真让它回答，它就告诉你该怎么配置密钥。

```python
# luban/agent/models.py，UnconfiguredChatModel（节选）
class UnconfiguredChatModel(BaseChatModel):
    reason: str = "尚未配置模型 API Key。"

    def bind_tools(self, tools, *, tool_choice=None, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise ModelNotConfiguredError(self.reason)
```

绑定工具的时候，它什么都不做，返回自己，于是组装顺利通过。只有到了真正生成回答的那一刻，才抛出错误。这个错误是专门定义的，里面带着给用户看的说明，外面的界面认得它，就能把说明展示出来。

替身什么时候登场？就在创建模型的那个函数里，标号对应前面列的要求：

```python
# luban/agent/models.py，create_chat_model（节选，标号对应要求）
primary_spec = (model_override or config.primary).strip()
if not primary_spec:                                              # ①
    raise ValueError("Model identifier must not be empty.")
kwargs = _build_init_kwargs(config)
try:
    primary = cast(BaseChatModel, _init_model_or_hint(primary_spec, kwargs))
except Exception as exc:
    if allow_unconfigured and is_missing_credentials_error(exc):  # ②
        return UnconfiguredChatModel(
            model_name=primary_spec,
            reason=format_unconfigured_hint(config, primary_spec),
        )
    raise                                                         # ③
```

有了替身，其他模块完全不用知道“没有密钥”这回事，照常工作就好。这种思路在编程里很常用：与其到处判断有没有，不如造一个什么都不做的。

### 装配工厂：六步造一个 Agent

装配工厂的职责是造 Agent，但请想一想，它该返回什么？

直接返回 Agent 行不行？好像够了。可是运行时除了跑对话，还要做别的：用户要看记忆，得找到记忆存储；用户点了同意，得通知审批策略。这些零件都是在工厂里造的，如果不一并交出来，运行时就只好自己再造一份，那就成了两份，数据对不上。

所以工厂返回的是一个包裹，里面有 Agent，也有配套的零件：

```python
# luban/agent/factory.py，LubanAgentBundle（节选）
@dataclass(slots=True)
class LubanAgentBundle:
    graph: CompiledStateGraph       # 造好的 Agent
    backend: CompositeBackend       # 文件系统
    memory_store: CuratedMemoryStore
    approval_policy: ApprovalPolicy
    session_archive: SessionArchive
    model_configured: bool = True   # 用的是真模型，还是替身
    ...
```

造的过程，固定是六步：

```mermaid
flowchart LR
    A["1 创建<br/>领域服务"] --> B["2 搭建<br/>文件系统"] --> C["3 创建<br/>模型"] --> D["4 准备工具<br/>和子代理"] --> E["5 排好<br/>中间件"] --> F["6 编译<br/>成 Agent"]
```

后面每一章，都是在往这六步里添东西。第 2 章在第二步，第 3 章在第一步和第五步，第 9 章在第四步。所以以后你想知道某个功能是怎么接进来的，到这个函数里找，一定能找到。

### 再往里看一层：备用模型的麻烦

六步里的第三步，创建模型，听上去最简单，其实藏着一个很典型的框架问题，值得停下来看看。

需求是这样的：主模型偶尔会出故障，用户希望配几个备用的，主模型不行就自动换上。

LangChain 正好有现成的办法，一个方法就能把几个模型串起来。最容易想到的写法，是把串好的东西直接交给 DeepAgents。

结果会怎样？出问题。因为串起来之后，它就不再是一个模型了，而是一个包装盒，盒子里才是模型。DeepAgents 拿到它，想问一句“你最多能装多少内容”，好决定什么时候压缩上下文，盒子答不上来，因为这个信息在里面的模型身上。

那就在交给框架之前，把盒子拆开：

```python
# luban/agent/models.py，unwrap_chat_model（节选）
if isinstance(model, RunnableWithFallbacks):
    primary = cast(BaseChatModel, model.runnable)
    fallbacks = [cast(BaseChatModel, fb) for fb in model.fallbacks]
    return primary, fallbacks
return model, []
```

主模型单独交给框架，它要什么信息都问得到。备用的那几个呢？换一条路，用中间件接进去：调用主模型失败了，中间件再依次去试备用的。

```python
# luban/agent/factory.py，build_luban_agent（节选）
if fallback_models:
    middlewares.append(ModelFallbackMiddleware(fallback_models[0], *fallback_models[1:]))
```

功能一模一样，但一个是把模型包起来，一个是在调用外面包一层。前者改变了模型的身份，后者没有。

这是用框架时经常遇到的一类问题：两个功能单独用都没问题，放在一起就打架。解决的思路往往是一样的，找到那个改变了身份的东西，把它换到外面一层去。

### 中间件的两种身份

第五步，排好中间件，也有讲究。看一眼工厂里的清单，会发现中间件其实有两种身份。

一种是**添加的**，框架里原本没有，比如记忆、归档、循环护栏，加上去就行。

另一种是**替换的**，框架里已经有一个，我们想换成自己的。文件系统、上下文压缩、技能，都属于这一种。如果直接加上去，就会有两个同时干活。

DeepAgents 给的办法，是看名字。你传进来的中间件，如果和它自带的重名，就原地替换；不重名，才当作新增的。

所以 Luban 里有一个很古怪的中间件，它什么都不做，只有一个名字：

```python
# luban/agent/factory.py（节选）
class _DisabledSubAgentMiddleware(AgentMiddleware[Any, Any, Any]):
    @property
    def name(self) -> str:
        return "SubAgentMiddleware"
```

它有什么用？用户关掉子代理的时候，派活的那个工具就不该出现。可框架没有提供这个开关。于是就放一个同名的空壳进去，把原来那个顶替掉，派活的工具自然就没了。

这里要提醒一句，这些名字就是接口。将来你看到哪个中间件的名字起得不好，千万别顺手改了。一改，框架认不出它，自带的那个就悄悄回来了，而且不会报任何错。

### 系统提示词：给它一份岗位说明

工厂造 Agent 的时候，还要给它一段话，告诉它你是谁、该怎么干活。这就是系统提示词。

这段话该写多长？很多人的第一反应是越细越好：要礼貌，要认真，写代码要有注释，回答要分点……一口气写上几百行。

可是系统提示词每次请求都要带上，越长越贵；而且条条都强调，就等于条条都没强调。所以换个问法：有哪些事，它不看这段话就一定会做错？只写这些。

Luban 的基础提示词，只有四句：

```python
# luban/agent/factory.py，_LUBAN_BASE_SYSTEM_PROMPT（节选）
"You are Luban, a helpful, accurate, and security-conscious coding and research assistant.\n\n"
"- File tools (...) use virtual paths rooted at `/` ..., while `execute` runs shell commands ..."
"- `grep` supports full regular expressions ... as well as literal text.\n"
"- For local coding, ... inspect and modify files directly rather than spawning subagents; ..."
```

第一句，说清身份。后面三句，每一句都对应一个它会犯的错。

第一个错，**弄混两种路径**。文件工具看到的根目录，是你的项目；执行命令的时候，看到的却是真实的电脑。两套路径不一样，不说清楚，它就会拿着一边的路径去另一边用。这两套路径是怎么来的，第 2 章会讲。

第二个错，**不敢用正则**。它可能以为搜索只能按字面来，其实 Luban 的搜索支持正则，得告诉它。

第三个错，**什么都派给子代理**。手里有了能派活的工具，它就总想派出去。读一两个文件这种小事，自己动手快得多。

你会发现，这里没有写项目的规矩，没有写用户的偏好，也没有写有哪些技能。那些内容因人而异、因项目而异，由后面几章的中间件，各自拼到这段话的后面。所以模型最终看到的系统提示词，是分段拼出来的：

```mermaid
flowchart LR
    A["基础提示词<br/>固定四句"] --> B["工具说明<br/>框架补上"] --> C["项目规矩<br/>第 5 章"] --> D["记忆<br/>第 5 章"] --> E["技能目录<br/>第 6 章"]
```

不变的写在这里，会变的让中间件来拼。将来你想往里加一句话，先问问自己：没有这一句，它真的会做错吗？

### 事件：运行时和界面的共同语言

再来看运行时怎么告诉界面进展。先列一列，一轮对话里会发生哪些值得说的事：模型吐出了几个字；开始用一个工具；工具有结果了；需要用户批准；出错了；结束了。

把它们一一定义成数据，就是事件：

```python
# luban/runtime/events.py（节选，每个类都是只读的数据类）
class TextDelta:          # 模型吐出几个字
    text: str

class ToolCallStart:      # 开始使用一个工具
    name: str
    args: dict[str, Any]
    call_id: str

class TurnCompleted:      # 一轮结束
    thread_id: str
    final_text: str
    stop_reason: str = "completed"
```

注意，这些事件里没有任何关于显示的东西，没有颜色，也没有排版。它只说发生了什么。终端收到“吐出几个字”，就打印出来；网页收到，就推送给浏览器；测试收到，就存进列表里检查。运行时只管说，怎么听是界面的事。

### 运行时：跑完一轮

万事俱备，来看运行时的核心，跑一轮对话。把边角都去掉，它的骨架是这样的：

```python
# luban/runtime/session.py，AgentSessionRuntime.run_turn（大幅简化）
async def run_turn(self, thread_id, user_input, *, on_event=None, ...):
    self._ensure_model_configured()          # 1. 模型能用吗
    bundle = self.bundle                     # 2. 认准这个 Agent
    config = {"configurable": {"thread_id": thread_id}, ...}
    async for mode, chunk in bundle.graph.astream(
        stream_input, config=config, stream_mode=["messages", "updates"]
    ):
        ...                                  # 3. 把进展翻译成事件
    completed = TurnCompleted(...)
    await emit_event(on_event, completed)    # 4. 宣布结束
    return completed
```

第一步，看看模型能不能用。如果现在用的是替身，就再去看一眼密钥文件，说不定用户刚刚填好。填好了，就重新造一个 Agent，不用重启。

第二步很容易被忽略：先把当前的 Agent 存到一个局部变量里。为什么要多此一举？因为这一轮跑到一半，用户可能正好换了模型，当前的 Agent 就变成了新的。如果每次都去拿“当前的”，这一轮就会前半截用旧的，后半截用新的。先认准一个，就能从一而终，新模型从下一轮开始生效。

第三步，开始跑，边跑边把进展翻译成事件。这里同时听两路消息：一路是零碎的文字，用来实时显示；另一路是每一步完成后的结果，用来知道调了什么工具。

第四步，宣布结束。

### 密钥刚填好，马上就能用

先补全骨架的第一步。用户看到提示，填好密钥，回来再说一句话，就该能用了，不用重启。那五条要求，一条条落成代码：

```python
# luban/runtime/session.py，_ensure_model_configured（节选）
if self.bundle.model_configured:                                  # ①
    return
for key, value in load_env_secrets(self.paths).items():           # ②
    if value:
        os.environ.setdefault(key, value)
try:
    self.bundle = self._build_bundle(                             # ③
        self.config, self._model_override,
        previous_bundle=self.bundle, allow_unconfigured=False,
    )
    return
except Exception as exc:
    if is_missing_credentials_error(exc):
        if self._model_override is None and self._try_adopt_ready_provider():   # ④
            return
        raise ModelNotConfiguredError(...) from exc               # ⑤
    raise
```

### 把骨架填满：一轮对话里的四个细节

骨架只有十几行，真正的代码有将近三百行。多出来的那些，都在处理什么？我们挑四个最要紧的。

第一个细节，听两路消息，到底各拿什么。

刚才说要同时听两路：一路是零碎的文字，一路是每一步的结果。为什么不只听一路？

只听文字，你会看到一个字一个字往外蹦，很流畅，但工具调用的参数也是一小段一小段吐出来的，还没拼完整，没法用。只听结果，拿到的工具调用是完整的，但要等这一步全部结束，用户又得干等。

所以各取所长：文字从第一路拿，图的是快；工具调用从第二路拿，图的是全。

```python
# luban/runtime/session.py，run_turn（大幅简化）
if mode == "messages":
    msg, _meta = chunk
    text = extract_text(msg.content)
    if text:
        streamed_parts.append(text)
        await emit_event(on_event, TextDelta(text=text))
elif mode == "updates":
    for tc in msg.tool_calls:          # 这里的 tool_calls 已经拼完整
        await emit_event(on_event, ToolCallStart(...))
```

第二个细节，同一件事可能会听到两遍。

一轮对话中途可能停下来等用户审批，同意之后再继续。下一步恢复的时候，框架可能会把之前的工具调用再报告一次。如果不管，界面上就会出现两条一模一样的“开始执行”。

办法是记一本账，每个工具调用都有编号，报过的编号记下来，再听到就跳过：

```python
# luban/runtime/session.py，run_turn（节选）
if call_id and call_id in emitted_tool_calls:
    continue
if call_id:
    emitted_tool_calls.add(call_id)
```

统计花了多少钱，也是同样的道理，同一条消息的用量只能算一次，不然账就不对了。

第三个细节，最后的回答是哪一句。

一轮结束时，要告诉界面“最终的回答”。最容易想到的，是把听到的文字全拼起来。

可是模型在动手之前，常常会先说一句“我来看看这个文件”，然后去读文件，再说“问题找到了”。全拼起来，就成了“我来看看这个文件问题找到了”，前言不搭后语。

所以真正要的，是最后一步说的那句话。前面拼起来的，只作为备用，万一最后一步什么都没说，才拿它顶上：

```python
# luban/runtime/session.py，run_turn（节选）
final_text = last_ai_text or "".join(streamed_parts)
```

第四个细节，用户中途喊停。

用户随时可能按下取消。要停下一轮正在跑的对话，先得找得到它。所以每一轮开始的时候，都要把自己登记到一张表里，按会话编号存着；结束的时候再划掉。取消，就是查表，找到那个任务，让它停下：

```python
# luban/runtime/session.py（节选）
def cancel_turn(self, thread_id: str) -> bool:
    task = self._active_tasks.get(thread_id)
    if task is None or task.done():
        return False
    task.cancel()
    return True
```

看起来简单，但请注意划掉的那一步。它不是直接删，而是先确认“表里登记的还是不是我”：

```python
# luban/runtime/session.py，run_turn 的收尾（节选）
if self._active_tasks.get(thread_id) is current_task:
    self._active_tasks.pop(thread_id, None)
```

为什么要多问这一句？设想同一个会话里，前一轮还在收尾，后一轮已经开始，并且登记了自己。这时前一轮如果不管三七二十一就删，删掉的就是后一轮的登记，用户再想取消，就找不到它了。

清理的时候，只清理属于自己的东西。这个做法，凡是有并发的地方都用得上。

### 热切换：造个新的，换上去

现在回头看换模型，已经非常简单了：

```python
# luban/runtime/session.py，update_model_config（节选）
new_cfg = self.config.model_copy(update={"model": normalized})
new_bundle = self._build_bundle(
    new_cfg, None, previous_bundle=self.bundle, allow_unconfigured=False,
)
self.config = new_cfg
self.bundle = new_bundle
```

用新配置造一个新的，造好了，再换上去。请注意这个顺序：**先造，后换。** 如果新模型的密钥有问题，造的时候就会报错，下面两行不会执行，用户还能用旧的继续聊。

还有一个细节，造新的时候，把旧的包裹也传了进去。因为旧的里面有一样东西不能丢：用户之前点过的“这次会话都允许”。总不能换个模型，就让人家重新点一遍。

### 换模型失败了，会怎样

再往深想一步。“先造后换”能保证出错时旧的还在，可有的设置不止一处，比如切换工作目录：要改运行时记着的目录，也要换掉 Agent。而造 Agent 的时候，又要用到新目录，所以目录只能先改。

那要是造到一半失败了呢？目录已经是新的，Agent 还是旧的，两边就对不上了。所以要准备好退路：

```python
# luban/runtime/session.py，set_workspace（节选）
prev_workspace = self.workspace_dir
self.workspace_dir = resolved
try:
    self.bundle = self._build_bundle(
        self.config, self._model_override, previous_bundle=self.bundle
    )
except Exception:
    self.workspace_dir = prev_workspace
    raise
```

先记住旧的，改成新的，试着造；失败了就改回去，再把错误报出来。要么全部成功，要么就像什么都没发生过。

你会在运行时里看到好几个这样的函数，换审批模式、更新配置，都是同一个写法。认得这个套路，它们就都读得懂了。

### 服务商：换一家，要换好几样

换模型，还有一个绕不开的现实问题。

同一家里换模型，只要换个名字。可要是换一家呢？名字要换，接口地址要换，密钥也要换，有时连协议都不一样。让用户每次都把这几样重新填一遍，太折磨人了。

看看哪些东西总是一起变：地址、协议、密钥的名字、有哪些模型。既然总是一起变，就该放在一起，当成一张名片：

```python
# luban/config/providers.py（节选）
class ProviderEntry(BaseModel):
    id: str
    name: str
    protocol: ProviderProtocol = "openai"      # 用哪种协议
    base_url: str = ""                         # 接口地址
    api_key_env: str                           # 密钥的名字，不是密钥
    models: list[str] = Field(default_factory=list)
    requires_key: bool = True                  # 本机的模型，可以不要密钥
```

管这些名片的类，叫 `ProviderStore`。对它的要求是这样几条：

1. 名片存成一个单独的文件，写入要完整，不能写到一半断掉。
2. 密钥本身不许出现，只记它在环境变量里叫什么。
3. 某一张名片坏了，跳过它，别连累其他的。
4. 当前正用着的模型，哪怕没登记过，也要能看到。

第二条，密钥的名字从哪来？不让用户自己起，而是按服务商的编号自动生成。这样两家的密钥永远不会撞名：

```python
# luban/config/providers.py
def derive_env_var(provider_id: str) -> str:
    upper = re.sub(r"[^A-Z0-9]+", "_", provider_id.upper()).strip("_") or "CUSTOM"
    return f"PROVIDER_{upper[:40]}_API_KEY"
```

有了名片，换一家就简单了：选中一张，把上面的协议、地址、密钥名字一起取出来，交给刚才那个热切换。终端里输入 `/model` 弹出的菜单，网页上的服务商设置，走的都是这条路。

那么多模型的名字，要用户自己抄吗？也不用。各家都有一个接口，能列出自己有哪些模型，只是各家的格式不同。`fetch_remote_models` 把这点差异包了起来，按协议去问，拿回来的都是一份干净的清单。

名片还顺便解决了另一个问题。还记得 `_ensure_model_configured` 的第四条要求吗：缺密钥的时候，看看有没有别家是配好的。怎么看？就是把名片挨个翻一遍，有模型、有密钥的，就试着用它造一个 Agent，成功了就换上。

## 七、跟着一句话走一遍

用户在终端里敲下：

```bash
luban run "你好"
```

入口读取配置，加载密钥，打开检查点数据库，然后创建运行时。

运行时一创建，就请工厂造 Agent。工厂走完六步，交出一个包裹。

接着，入口把“你好”交给运行时。运行时检查模型，认准 Agent，开始跑。模型每吐出几个字，运行时就发出一个事件，终端收到，立刻打印出来。

最后，一轮结束的事件发出，终端换行，程序退出。

如果这时候还没有配置密钥呢？它会告诉你怎么办：

```text
尚未配置模型（openai:gpt-4o）的 API Key（缺少环境变量 OPENAI_API_KEY）。
请任选一种方式完成配置：
  1. 运行 `luban web` 在浏览器设置页 → Provider 中可视化填入 API Key 和模型；
  2. 在 ~/.luban/.env 中写入 `OPENAI_API_KEY=你的密钥`，然后直接发送消息。
```

从头到尾，终端只做了两件事：把用户的话递进去，把收到的事件打印出来。所以要再做一个网页，只需要换一种递法、换一种显示法，中间的一切都不用改。

以后想改东西，也有了方向：加一个配置项，去配置模块；接一家新的模型，去模型模块；给 Agent 加能力，去装配工厂；改一轮对话的流程，去运行时；换个显示方式，去入口层。

## 八、怎么证明它是对的

最值得验证的，是新用户第一次启动的体验。有一个测试，完整地演了一遍：

```python
# tests/integration/test_runtime.py（节选）
# test_runtime_starts_without_api_key_and_recovers_after_env_setup
assert runtime.is_model_configured is False
with pytest.raises(ModelNotConfiguredError, match="尚未配置模型"):
    await runtime.run_turn("t-unconf", "hello")
paths.env_file.write_text("OPENAI_API_KEY=sk-test-lazy-123\n", encoding="utf-8")
runtime._ensure_model_configured()
assert runtime.is_model_configured is True
```

没有密钥，程序照样启动，只是标记为未配置。这时候说话，会得到一个清楚的提示。然后往密钥文件里写一个密钥，不重启，再检查一次，它已经可以用了。

```bash
.venv/bin/pytest -q tests/integration/test_runtime.py -k without_api_key
```

## 九、它还不完美

第一个，**单次运行时，提示藏在一堆报错里**。没有密钥的时候执行刚才那条命令，确实会告诉你怎么配置，但前面跟着一大段程序堆栈。终端入口没有接住那个专门的错误。

第二个，**跨厂商切换模型不顺畅**。从菜单里选，会把整张名片一起换掉，没有问题。但如果直接在 `/model` 后面敲上模型名，就只换了名字，接口地址和密钥还是原来那家的，换到另一家就可能连不上。备用模型也一样，它们和主模型共用同一套地址和密钥，所以没法用甲厂商给乙厂商做备份。

这两个问题都不难改，位置也很明确，适合用来熟悉这一章的代码。

## 十、回头看这一章

这一章真正的主角，不是对话，而是那条分界线：**造的归造，用的归用；Agent 可以随时扔掉，对话永远留着。**

想通了这一点，热切换、多个界面，都成了顺手的事。以后你设计别的系统，也可以问问自己：哪些东西是可以随时重建的，哪些东西是必须留住的？把它们分开，很多麻烦就不会发生。

现在 Luban 能说话了。可你让它“给项目加个测试”，它只能告诉你该怎么写。它有嘴，没有手。下一章，我们给它一双手。
