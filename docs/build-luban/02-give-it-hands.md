# 第 2 章　给它一双手

## 一、光说不练

现在的 Luban 能说话了。你问它：我的项目里有哪些文件？它会很诚恳地告诉你：我看不到你的文件，你可以运行某某命令查看，再把结果贴给我。

它就像一个坐在电话那头的专家，什么都懂，就是够不着你的电脑。

要让它干活，就得给它一双手：能看文件，能改文件，能搜索，能运行命令。

框架其实已经提供了这些工具。所以这一章的重点，不是“怎么写一个读文件的函数”，而是另一个更要紧的问题：**这双手，能伸到哪里？**

## 二、把需求拆开

先想象一下，如果什么都不管，直接把电脑上的文件操作全交给它，会怎样？

它想看你的项目，可能顺便翻到了你的私人照片。它想改一个配置文件，路径写错了，改到了系统目录。它想更新一条记忆，不经过任何检查，直接把整个文件覆盖了。

所以，这个需求可以拆成四个问题。

第一，**手能伸到哪里？** 它应该只能碰你指定的项目目录。

第二，**有些东西只能看，不能碰，怎么办？** 比如记忆和技能，它需要读，但不能随便改。

第三，**还有别的工具怎么加？** 除了文件，它还要能抓网页、搜历史、管理记忆，以后还会越来越多。得有一个统一的地方来登记。

第四，**工具太多了怎么办？** 每个工具的说明都要发给模型，工具越多，花的钱越多，模型也越容易挑花眼。所以得能按需开关。

验收的标准是：用文件工具，碰不到项目目录以外的东西；受保护的目录只能读；加一个新工具，不用改动其他工具；没开启的工具，模型根本看不到。

## 三、给它一张假地图

先来解决第一个问题，怎么限制它的手。

一个直接的想法，是在每个工具里检查路径：读文件的时候查一遍，写文件的时候查一遍，搜索的时候再查一遍。这样能用，但只要有一个工具忘了查，就漏了。

另一个想法更巧妙：**不给它看真实的地图**。

我们给模型一张假地图。在这张地图上，世界的根就是你的项目目录。它要读“斜杠 main.py”，实际读的是你项目里的 main.py。它眼里没有你的照片，没有系统目录，因为地图上压根就没画。

```mermaid
flowchart LR
    subgraph V["模型看到的地图"]
        A["/"]
        B["/memories/"]
        C["/skills/"]
        D["/builtin-skills/"]
    end
    subgraph P["电脑上的真实位置"]
        A2["你的项目目录"]
        B2["用户目录下的记忆"]
        C2["用户目录下的技能"]
        D2["Luban 自带的技能"]
    end
    A --> A2
    B --> B2
    C --> C2
    D --> D2
```

这张图就是**虚拟文件系统**。检查只需要做一次，就在地图翻译成真实位置的那一刻。所有工具都看同一张地图，想漏都漏不掉。

它还有一个额外的好处。记忆和技能其实放在你的用户目录下，离项目很远，但我们可以把它们画到地图上，挂在不同的路径下。在模型看来，它们就像项目里的几个文件夹，同一套读文件的工具就能读。

DeepAgents 已经提供了这种能力，叫**组合后端**：一个默认的后端管项目目录，再加几个，按路径前缀分别管各自的地盘。我们要做的，是决定这张地图怎么画。

## 四、两种能力，两条路

地图解决了“能看到哪里”，接下来是“能做什么”。

仔细看看，Luban 的工具其实分两类。一类是通用的，读写文件、搜索、执行命令，所有编程助手都需要。另一类是自己特有的，记忆、技能、搜索历史、抓取网页。

通用的那一类，DeepAgents 的文件系统中间件已经写好了，只要把画好的地图交给它就行。

特有的那一类，得我们自己写。第 5 章会专门讲记忆工具是怎么写的，这里我们关心的是：写好以后，怎么管理？

最简单的办法，是在工厂里直接列出来：这里加一个，那里加一个。但问题马上就来了。记忆功能关掉的时候，记忆工具也不该出现。调研用的子代理，只能用其中两个。用户在命令行里想看看有哪些工具、哪些开着。到处都要判断，到处都要抄一遍清单。

所以我们需要一本**登记簿**。每个工具来登记一次，写清楚自己叫什么、属于哪一组、什么条件下可用、怎么制造。谁想要工具，就来登记簿上查。

## 五、划分模块

于是模块就清楚了，一共两块。

```mermaid
flowchart TD
    F["装配工厂"]
    F --> B["后端模块<br/>画地图"]
    F --> R["工具登记簿"]
    B --> FS["文件系统中间件（框架自带）<br/>读、写、搜索、执行命令"]
    R --> T["领域工具<br/>记忆、技能、历史、网页"]
    FS --> A["Agent"]
    T --> A
```

```text
luban/
├── agent/backend.py       后端模块：画地图，定权限
├── runtime/input_expander.py   用户的快捷输入：@文件、!命令
└── tools/
    ├── registry.py        工具登记簿
    ├── memory_tool.py     记忆工具
    ├── session_search_tool.py
    └── web_tools.py       抓取网页
```

## 六、详细设计：要写哪些类和函数

模块有两块，后端和登记簿。现在对着验收标准，看看各需要哪些函数。

| 验收标准 | 由谁负责 | 输入 → 输出 |
|---|---|---|
| 碰不到项目以外 | `build_luban_backend()` | 项目目录 → 后端，加权限规则 |
| 受保护的目录只读 | 同上 | 同上 |
| 搜索也不能越界 | `_normalize_search_root()` | 模型给的路径 → 真实路径，或错误 |
| 加工具不影响别人 | `ToolsetRegistry.register()` | 一份登记信息 → 无 |
| 没开的工具看不到 | `ToolsetRegistry.build_tools()` | 零件、启用的组 → 工具列表 |
| 不能访问内网 | `validate_public_http_url()` | 网址 → 无，或拒绝的原因 |
| 用户能直接递文件 | `expand_at_references()` | 用户的话 → 带上文件内容的话 |

```mermaid
classDiagram
    class ToolSpec {
        +name
        +toolset
        +factory
        +check_fn
    }
    class ToolContext {
        +config
        +memory_store
        +skill_manager
        +session_archive
    }
    class ToolsetRegistry {
        -_specs
        +register(spec)
        +resolve_toolset_names(enabled)
        +build_tools(ctx, enabled_toolsets, extra_tools)
        +describe_catalog(config)
    }
    class _RegexGrepMixin {
        +grep(pattern, path, glob)
    }
    class _RegexLocalShellBackend
    class _RegexFilesystemBackend
    ToolsetRegistry o-- ToolSpec : 登记
    ToolsetRegistry ..> ToolContext : 造工具时取零件
    _RegexGrepMixin <|-- _RegexLocalShellBackend
    _RegexGrepMixin <|-- _RegexFilesystemBackend
```

看看右边那三个类。为什么要把搜索单独做成一个类，而不是在后端里直接改？因为后端有两个，一个能执行命令，一个是只读的，两个都要用新的搜索。写成独立的一块，混进两个后端里，代码就只有一份。

### 函数一：build_luban_backend

```python
# luban/agent/backend.py
def build_luban_backend(
    workspace_dir: Path, paths: LubanPaths, *, shell_timeout: int = 120, read_only: bool = False,
) -> tuple[CompositeBackend, list[FilesystemPermission]]: ...
```

要求：

1. 项目目录先转成绝对路径，后面所有的检查都以它为准。
2. 只读时，选用没有执行能力的后端；否则选能执行的。
3. 执行命令时，不继承环境变量，并且有超时。
4. 记忆、用户技能、自带技能，三条路分别挂载。
5. 这三处一律禁写；只读时，全部禁写。

为什么它返回两样东西，后端和权限？因为这两样必须配套。如果分成两个函数，就可能有人拿了只读的后端，却配了可写的权限。一起返回，就不容易配错。

### 函数二：_normalize_search_root

```python
# luban/agent/backend.py
def _normalize_search_root(cwd: Path, raw_path: str | None) -> tuple[Path | None, str | None]: ...
```

要求：

1. 没给路径，就从项目根目录搜。
2. 真实路径和假地图上的路径，都要认得。
3. 算出真实位置之后，必须再确认它在项目里。
4. 越界或不存在，返回错误，而不是抛异常，因为这个错误要交给模型看。

第四条决定了它的返回值：一对值，前一个是结果，后一个是错误，总有一个是空的。Luban 里有好几个函数都是这个样子。

### 类：ToolsetRegistry

它只有一个内部状态，就是一个字典，从工具名找到登记信息。四个方法的要求分别是：

1. `register`：登记时就检查组名，写错了当场报错；同名的，后来的覆盖前面的。
2. `resolve_toolset_names`：把“全部”展开成具体的组；不认识的组名，报错。
3. `build_tools`：只造启用的、满足条件的；内置的排在外来的前面；不许重名。
4. `describe_catalog`：只报告情况，不许真的去造工具。

## 七、逐个模块，从设计到实现

### 后端模块：画地图

画地图要回答两个问题：哪条路通向哪里，哪些地方不许写。

先画路：

```python
# luban/agent/backend.py，build_luban_backend（节选）
default_backend = _RegexLocalShellBackend(
    root_dir=workspace,
    virtual_mode=True,
    timeout=shell_timeout,
    inherit_env=False,
)
routes = {
    "/memories/": FilesystemBackend(root_dir=paths.memories_dir, virtual_mode=True),
    "/skills/": FilesystemBackend(root_dir=paths.skills_dir, virtual_mode=True),
    "/builtin-skills/": FilesystemBackend(root_dir=BUILTIN_SKILLS_DIR, virtual_mode=True),
}
```

默认的后端管项目目录，其余三条路，各管各的。每一个都打开了虚拟模式，意思就是使用假地图，想用两个点往上跳，是跳不出去的。

请留意最后那个参数，不继承环境变量。为什么？因为你的密钥就放在 Luban 进程的环境变量里。如果执行命令时把它们带过去，模型只要打印一下环境变量，密钥就全暴露了。不给，就不会泄露。

路画好了，再定权限：

```python
# luban/agent/backend.py，build_luban_backend（节选）
protected_paths = ["/memories/**", "/skills/**", "/builtin-skills/**"]
if read_only:
    protected_paths.append("/**")
permissions = [
    FilesystemPermission(operations=["write"], paths=protected_paths, mode="deny")
]
```

这三个地方，可以看，不许写。想改记忆和技能，只能走专门的工具，那里有加锁、有检查。这就堵上了“用普通的文件工具绕过检查”这条路。

### 一个容易踩的坑：只读到底怎么算只读

上面的代码里有一个只读的选项。开启以后，就把整张地图都设成不许写。这样够了吗？

不够。还有命令行。就算不许写文件，模型照样可以执行一条命令，把内容写进去。文件权限管得住文件工具，管不住命令。

所以，真正的只读，不能只靠权限，得把工具拿走：

```python
# luban/agent/backend.py，build_luban_backend（节选）
if read_only:
    default_backend = _RegexFilesystemBackend(root_dir=workspace, virtual_mode=True)
```

只读的时候，换一个不会执行命令的后端。框架发现它没有这个能力，就不会把执行命令的工具交给模型。连工具都没有，自然无从绕过。

想让它做不到一件事，最可靠的办法不是禁止，而是不给它工具。这个想法，在第 9 章做评审子代理的时候，还会再用一次。

### 给搜索换个引擎

后端的名字前面都带着“正则”两个字，这是怎么回事？

框架自带的搜索，只能按字面搜。可是模型写惯了正则表达式，它会很自然地搜“foo 竖线 bar”，意思是找 foo 或者 bar。按字面去搜，当然什么都找不到，它就以为项目里没有这个东西，于是得出了错误的结论。

你可以在说明里告诉它不支持正则，但它经常会忘。更好的办法是顺着它的习惯，让搜索真的支持正则：

```python
# luban/agent/backend.py（节选）
class _RegexLocalShellBackend(_RegexGrepMixin, LocalShellBackend):
    """具备正则 `grep` 与路径归一化能力的可执行本地工作区后端。"""
```

把搜索功能写成一个独立的小模块，混进原来的后端里，替换掉其中的搜索方法，其他的都不动。

这里有一条很实用的经验：当模型总是用错一个工具时，与其纠正模型，不如修改工具。

### 换引擎的时候，要想到的三件事

说起来只是“支持正则”，真要写，会碰到三个问题。

第一个，模型给的路径，到底是哪种路径？

按照假地图的约定，它应该说“斜杠 src”。最简单的写法，就是把这个路径接到项目目录后面。

可是模型不总是守约定。它之前可能执行过一条命令，看到了项目的真实路径，于是搜索的时候，就把完整的真实路径填了进来。如果还是直接往后接，就成了项目目录后面又接一遍项目目录，自然找不到。

所以要先分辨：这个路径如果本来就在项目里，那它是真实路径，直接用；否则，就当它是假地图上的路径，去掉开头的斜杠，再往后接：

```python
# luban/agent/backend.py，_normalize_search_root（节选）
if candidate_raw.is_absolute():
    resolved_abs = candidate_raw.resolve()
    if resolved_abs == root or resolved_abs.is_relative_to(root):
        target = resolved_abs                              # 本来就是真实路径
    else:
        target = (root / cleaned.lstrip("/")).resolve()    # 假地图上的路径
else:
    target = (root / cleaned).resolve()
if target != root and not target.is_relative_to(root):
    return None, f"Path {raw_path!r} escapes workspace root."
```

最后那个检查必须放在最后，而且必须是在算出真实位置之后。因为项目里可能有一个软链接，名字普普通通，却指向外面。只看名字是看不出来的，非得走到头，看看它到底落在哪里。

第二个，正则写错了怎么办？

模型想搜一段代码，里面有个左括号。在正则里，括号是有特殊含义的，单独一个左括号，就是一个错误的写法。

报错吗？那模型就得再来一次。其实它的意图很清楚，就是想找这几个字。所以更体贴的做法是：先当正则搜，如果写法不对，就退一步，按字面再搜一遍：

```python
# luban/agent/backend.py，_grep_with_python（节选）
try:
    regex = re.compile(pattern)
except re.error:
    regex = re.compile(re.escape(pattern))
```

第三个，用户没装搜索工具怎么办？

最快的搜索工具叫 ripgrep，但不能要求每个人都装。所以准备两套：装了就用快的，没装就用 Python 慢慢找，结果的格式完全一样，上面的人分辨不出来。

不过要老实说一句，两套引擎并非分毫不差。快的那套会自动跳过 Git 忽略的文件，比如装依赖的目录；慢的那套不会。所以在没装 ripgrep 的电脑上，可能会搜出一大堆依赖里的代码。

### 工具登记簿：登记一次，到处可查

再来看登记簿。每个工具登记时要写什么？对照前面的需求：叫什么，用来去重；属于哪一组，用来成批开关；可用的条件；还有怎么制造。

```python
# luban/tools/registry.py（节选）
@dataclass(frozen=True, slots=True)
class ToolSpec:
    name: str
    toolset: str                                        # 属于哪一组
    description: str
    factory: Callable[[ToolContext], BaseTool]          # 怎么制造
    check_fn: Callable[[LubanConfig], bool] | None = None   # 什么时候可用
```

你可能会问，为什么登记的是“怎么制造”，而不直接登记造好的工具？

因为制造工具需要零件。记忆工具要有记忆存储，搜索历史的工具要有会话归档。登记的时候，这些零件还不存在，要等工厂准备好了才有。所以先记下制造方法，等零件齐了再造。

那么多零件怎么传？放进一个篮子，叫工具上下文。每个工具从篮子里拿自己需要的：

```python
# luban/tools/registry.py，build_default_registry（节选）
registry.register(
    ToolSpec(
        name="memory",
        toolset="learning",
        description="Manage curated MEMORY.md and USER.md entries.",
        factory=lambda ctx: create_memory_tool(ctx.memory_store),
        check_fn=lambda cfg: cfg.memory.enabled,
    )
)
```

这样登记就很清楚了：我叫记忆，属于学习组；请从篮子里拿出记忆存储来造我；只有配置里打开了记忆功能，我才可用。

登记簿自己的代码，也很短：

```python
# luban/tools/registry.py（节选）
def register(self, spec: ToolSpec) -> None:
    if spec.toolset not in TOOLSETS:
        raise ValueError(f"Unknown toolset {spec.toolset!r} for tool {spec.name!r}.")
    self._specs[spec.name] = spec

def resolve_toolset_names(self, enabled: Sequence[str]) -> set[str]:
    resolved: set[str] = set()
    for name in enabled:
        if name in _LEGACY_IGNORED_TOOLSETS:
            continue
        if name not in TOOLSETS:
            raise ValueError(f"Unknown toolset {name!r}.")
        if name == "full":
            resolved.update(_CONCRETE_TOOLSETS)
        else:
            resolved.add(name)
    return resolved
```

注意登记时的那个检查。组名写错，如果不检查会怎样？工具登记成功，却永远不会出现，也没有任何报错，找半天都找不到原因。错误要在最早的地方暴露，这里一行代码，能省下以后的一个下午。

以后要加一个新工具，只要写好工具，再来这里登记一条，剩下的开关、查询、去重，全是现成的。

### 造工具的时候，过三道关

登记簿里的工具，最后要造出来交给模型。哪些能造，要过三道关：

```python
# luban/tools/registry.py，ToolsetRegistry.build_tools（节选）
for spec in self._specs.values():
    if spec.toolset not in active_toolsets:                          # 第一关：组开了吗
        continue
    if spec.check_fn is not None and not spec.check_fn(ctx.config):  # 第二关：条件满足吗
        continue
    built = spec.factory(ctx)
    if built.name not in seen_names:                                 # 第三关：重名了吗
        tools.append(built)
        seen_names.add(built.name)
```

第一关看组，用户没打开的组，整组跳过。第二关看条件，比如记忆功能关了，记忆工具就不造。第三关看重名。

这里的顺序是有讲究的。前两关都只看登记信息，不动手造；过了两关，才真正去造。因为造工具可能要花力气，不该造的就别造。

前两关还有一个用处。用户想看看“我有哪些工具，哪些没开，为什么没开”，登记簿照样只看登记信息就能回答，一个工具都不用造。这就是当初“登记制造方法，而不是登记成品”的另一个回报。

最后，从外面来的工具，比如第 6 章的 MCP 工具，会排在内置工具的后面，再过一次重名的关。也就是说，万一重名，内置的优先。这是故意的：不能让外面来的东西，顶替掉我们自己的工具。

### 一个要格外小心的工具：抓网页

最后看一个特殊的工具，抓取网页。它看起来人畜无害，给个网址，返回内容。危险在哪里？

想想你的电脑所在的网络。除了公网，还有内网：路由器的管理页面，公司的内部系统，本机上正在跑的服务。如果有人在网页里藏了一句话，引诱模型去访问这些地址，模型就成了别人伸进内网的手。这种攻击叫服务端请求伪造。

所以，访问之前要先查地址，只要指向内网，就拒绝。但只查一次够吗？不够。一个公网的网址，可以在访问后跳转，跳到内网去。所以每跳一次，都要重新查：

```python
# luban/tools/web_tools.py，web_fetch_tool（节选）
for _ in range(_MAX_REDIRECTS + 1):
    if (err := validate_public_http_url(current_url)) is not None:
        return json.dumps({"success": False, ...})
    with httpx.stream("GET", current_url, follow_redirects=False, ...) as response:
        if 300 <= response.status_code < 400 and (...):
            current_url = urljoin(current_url, location)
            continue
```

关键就是关掉自动跳转，改成自己一步一步跳，每一步先查再走。

### 用户也想伸手：@文件 和 !命令

到现在为止，都是模型自己伸手去拿东西。但有时候，用户更清楚该看什么。

他想说：看看 auth.py 这个文件，帮我重构一下。模型收到以后，要先调一次工具，把文件读进来，再开始想。多一个来回，又慢又费钱，还可能读错文件。明明用户已经指名道姓了，为什么不直接把文件内容一起递过去？

所以 Luban 给了用户两个小记号。在文件名前面写一个 @，这个文件的内容就会跟着这句话一起送出去。在开头写一个感叹号，后面的就当成命令直接执行，结果带进下一句话里。

```text
重构一下 @src/auth.py
!pytest -q
```

先看 @ 怎么做。听起来就是找到 @ 后面的路径，读出来，拼上去。对 `expand_at_references` 这个函数，要求有五条：

1. 只认句子开头或者空格后面的 @，不能把邮箱当成文件。
2. 路径必须在项目里，越界的不展开。
3. 找不到的，原样留着，不报错。用户可能只是想打一个 @。
4. 二进制文件不读内容，只说一句它有多大；文件夹只列目录。
5. 单个文件有上限，加起来也有上限，免得一次撑爆。

第二条，又是那个老朋友，先算出真实位置，再检查：

```python
# luban/runtime/input_expander.py，expand_at_references（节选）
candidate = (root / cleaned).resolve()
try:
    rel = candidate.relative_to(root).as_posix()
except ValueError:
    continue                     # 跑到项目外面去了，不理它
if not candidate.exists():
    continue                     # 没有这个文件，原样留着
```

这里有人会问：这是用户自己输入的，又不是模型，还要防吗？要防。用户可能从网上复制了一段话贴进来，里面恰好藏着一个指向外面的路径。

最后拼上去的时候，用一对标签把内容包起来，写明是哪个文件。这样模型才分得清，哪些是用户说的话，哪些是文件里的内容。

再看感叹号。它直接在你的项目目录里执行命令，不经过审批，因为这是用户亲手敲的，就跟他自己在终端里敲一样。执行有超时，输出太长会截断，最近三次的结果，会跟着下一句话一起送给模型。

这两个记号的代码，为什么放在运行时，而不是工具里？还是那个问题：由谁触发？工具是模型触发的，而这两个是用户触发的，在模型开口之前就处理完了。而且终端和网页都要用到 @，所以放在两边都够得着的地方。

### 装进工厂

两个模块都好了，在工厂里接上：

```python
# luban/agent/factory.py，build_luban_agent（节选，参数有省略）
backend, permissions = build_luban_backend(workspace_dir, paths, ...)
tool_ctx = ToolContext(config=config, memory_store=memory_store, ...)
tools = build_default_registry().build_tools(tool_ctx, extra_tools=extra_tools, ...)
middlewares.append(FilesystemMiddleware(backend=backend, permissions=permissions, ...))
```

先画地图，再把零件装进篮子，从登记簿造出工具，最后把地图交给文件系统中间件。

## 八、跟着一个动作走一遍

用户说：看看项目里谁用到了 pytest。

模型收到这句话，同时也收到了一份工具清单。它决定用搜索，关键词是 pytest，范围是根目录。

请求到了文件系统中间件，中间件交给组合后端。后端一看，路径以斜杠开头，没有匹配到记忆、技能那几条路，于是交给默认的后端，也就是你的项目目录。

默认后端把“根目录”翻译成真实的位置，确认没有越界，然后开始搜索。找到之后，再把真实路径翻译回假地图上的路径，交还给模型。

真跑一遍。这次让它多走一步，试着去读项目外面的文件：

```text
luban> 谁用到了测试框架？
[tool:start] grep(pattern='pytest|unittest', path='/')
[tool:result] grep: /src/app.py
[tool:start] read_file(file_path='/../../etc/hostname')
[tool:result] read_file: Error: Path traversal not allowed: /../../etc/hostname
只有 src/app.py 用到了 pytest。
```

搜索用的是正则，结果是假地图上的路径；想往外跳，被挡了回来。

从头到尾，模型都不知道你的项目真正放在哪里。

以后想改东西：想调整能访问的范围，去后端模块；想加一个工具，先写工具，再去登记簿登记；想改工具默认开哪些，去看配置里的工具组。

## 九、怎么证明它是对的

最关键的，是只读模式是不是真的只读。这个测试造了两个 Agent，一个可读写，一个只读，然后检查模型到底收到了哪些工具：

```python
# tests/integration/test_agent_e2e.py（节选）
# test_e2e_read_only_backend_omits_execute_and_enforces_permissions
assert "execute" not in ro_llm.bound_tool_names
assert "execute" in rw_llm.bound_tool_names
assert "write_file" not in ro_llm.bound_tool_names
```

它没有去测试“写入会不会被拒绝”，而是直接确认：只读的那个模型，根本不知道有写文件和执行命令这两个工具。这正是我们想要的效果。

```bash
.venv/bin/pytest -q tests/integration/test_agent_e2e.py -k read_only_backend
```

## 十、它还不完美

第一个，也是最要紧的：**假地图管不住命令行**。文件工具确实碰不到项目以外的地方，但执行命令用的是真实的系统。一条命令，照样能看到你的用户目录，也能直接改写记忆文件。所以这张地图防的是无心之失，防不住存心绕过。要真正隔离，得用容器之类的沙箱。

第二个，**抓网页默认是关着的**。登记簿里有这个工具，但默认只开启学习那一组。很多人以为它不会上网，其实是没有打开。

第三个，**感叹号执行的命令，看得到密钥**。前面说过，模型执行命令时不给它环境变量，可用户自己用感叹号执行的命令，却是带着的。我试过，用它打印环境变量，密钥会原样进入对话，发给模型厂商。

## 十一、回头看这一章

这一章我们给了 Luban 一双手，但花心思最多的，是这双手的边界。

记住两个办法就够了：**想限制它能看到什么，就给它一张假地图；想限制它能做什么，就不给它那个工具。** 比起事后一遍遍检查，从一开始就让它够不着，要可靠得多。

不过你也看到了，有一样工具，地图管不住，又不能不给，那就是执行命令。没有它，跑不了测试，装不了依赖，什么活都干不成。可有了它，一条命令就可能删光你的文件。

这把最锋利的刀，该怎么交到它手里？下一章见。
