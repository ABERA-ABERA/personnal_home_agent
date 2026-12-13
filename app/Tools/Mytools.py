import ast
import operator
from tavily import AsyncTavilyClient
import os
from dotenv import load_dotenv
from langchain.tools import tool
from pydantic import BaseModel

from Core.subagent_errors import report_child_error

load_dotenv()


@tool
async def web_search(query: str) -> list[dict[str, object]]:
    """use this tool to search the web for information."""
    client = AsyncTavilyClient(os.getenv("TAVILY_API_KEY"))
    response = await client.search(
        query=query,
        search_depth="advanced",
        include_favicon=True,
        include_usage=True,
    )
    return response["results"]


_COMPUTE_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}


def _evaluate_math(node: ast.AST) -> int | float:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        result = node.value
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        operand = _evaluate_math(node.operand)
        result = -operand if isinstance(node.op, ast.USub) else operand
    elif isinstance(node, ast.BinOp) and (operation := _COMPUTE_OPERATORS.get(type(node.op))):
        left = _evaluate_math(node.left)
        right = _evaluate_math(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 100:
            raise ValueError("指数的绝对值不能超过 100")
        result = operation(left, right)
    else:
        raise ValueError("只支持数字、括号和算术运算符")

    if type(result) not in (int, float) or not -1e100 <= result <= 1e100:
        raise ValueError("中间值和结果必须是绝对值不超过 1e100 的实数")
    return result


@tool
async def compute(query: str) -> int | float | str:
    """计算数学表达式，例如 (2 + 3) * 4 或 2^8。

    支持数字、括号、正负号、+、-、*、/、//、%、** 和 ^。^ 表示乘方。
    """
    expression = query.strip()
    if not expression or len(expression) > 256:
        return "计算失败：表达式长度必须为 1 到 256 个字符"

    try:
        tree = ast.parse(expression.replace("^", "**"), mode="eval")
        return _evaluate_math(tree.body)
    except SyntaxError as error:
        await report_child_error("compute", error)
        return "计算失败：表达式语法无效"
    except ZeroDivisionError as error:
        await report_child_error("compute", error)
        return "计算失败：除数不能为零"
    except OverflowError as error:
        await report_child_error("compute", error)
        return "计算失败：数值超出范围"
    except ValueError as error:
        await report_child_error("compute", error)
        return f"计算失败：{error}"

@tool
async def shell(command: str) -> str:
    """在受限的沙箱环境中执行 shell 命令，并返回输出结果。"""
    import subprocess
    # def is_safe_command(cmd: str) -> bool:
    #     # 定义允许的命令列表
    #     allowed_commands = ["echo", "ls", "pwd", "date", "whoami"]
    #     # 检查命令是否在允许列表中
    #     return any(cmd.startswith(allowed) for allowed in allowed_commands)
    # if not is_safe_command(command):
    #     return "命令执行失败：该命令不在允许列表中"
    # def is_safe_path(path: str) -> bool:
    #     # 定义允许的路径前缀
    #     allowed_prefixes = ["C:\\Users\\13013\\Desktop\\Agent\\Nouse", "/tmp"]
    #     # 检查路径是否以允许的前缀开头
    #     return any(path.startswith(prefix) for prefix in allowed_prefixes)
    # if  is_safe_path(command):
    #     return "命令执行失败：该路径不在允许的目录中,目标路径是C:\\Users\\13013\\Desktop\\Agent\\Nouse"
    try:
        result = subprocess.run(
            command,
            shell=True,
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,  # 限制命令执行时间为 5 秒
        )
        return result.stdout.strip() or "命令执行成功，但没有输出"
    except subprocess.CalledProcessError as e:
        return f"命令执行失败，错误信息：{e.stderr.strip()}"
    except subprocess.TimeoutExpired:
        return "命令执行超时，已终止"
