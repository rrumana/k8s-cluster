"""Finite scalar arithmetic for research. No Python execution or external I/O."""
import ast
import math
import operator

FUNCTIONS = {'abs':abs, 'min':min, 'max':max, 'sqrt':math.sqrt,
             'log':math.log, 'log10':math.log10, 'exp':math.exp}
BINARY = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul,
          ast.Div:operator.truediv, ast.Pow:operator.pow, ast.Mod:operator.mod}


def calculate(expression):
    if not isinstance(expression,str) or not 1 <= len(expression) <= 512:
        raise ValueError('Use a scalar arithmetic expression of 1–512 characters')
    try:
        tree=ast.parse(expression.strip(),mode='eval')
    except SyntaxError as error:
        raise ValueError('Use a valid scalar arithmetic expression') from error
    if sum(1 for _ in ast.walk(tree)) > 128:
        raise ValueError('Simplify the arithmetic expression')

    def evaluate(node):
        if isinstance(node,ast.Constant) and type(node.value) in (int,float):
            value=float(node.value)
        elif isinstance(node,ast.Name) and node.id in ('pi','e'):
            value=getattr(math,node.id)
        elif isinstance(node,ast.UnaryOp) and isinstance(node.op,(ast.UAdd,ast.USub)):
            value=evaluate(node.operand)*(1 if isinstance(node.op,ast.UAdd) else -1)
        elif isinstance(node,ast.BinOp) and type(node.op) in BINARY:
            left,right=evaluate(node.left),evaluate(node.right)
            if isinstance(node.op,ast.Pow) and abs(right)>10000:
                raise ValueError('Exponent exceeds the numerical bound')
            value=BINARY[type(node.op)](left,right)
        elif isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id in FUNCTIONS and not node.keywords and 1<=len(node.args)<=8:
            value=FUNCTIONS[node.func.id](*(evaluate(arg) for arg in node.args))
        else:
            raise ValueError('Use numbers, arithmetic, pi/e, and abs/min/max/sqrt/log/log10/exp')
        if not isinstance(value,(int,float)) or not math.isfinite(value):
            raise ValueError('Arithmetic must produce finite real numbers')
        return value
    try:
        value=evaluate(tree.body)
    except (ArithmeticError,TypeError) as error:
        raise ValueError('Invalid or non-finite arithmetic') from error
    return {'expression':expression,'value':value,'precision':'IEEE 754 double',
            'notice':'Numerical evaluation only. State units and check the underlying assumptions separately.'}
