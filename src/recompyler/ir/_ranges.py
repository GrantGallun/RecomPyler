"""Integer endpoint transfer for IR facts and standalone emission.

Adapted from PyPy optimizeopt/intutils.py and ruleopt/proof.py (PyPy 8.0.1).
Copyright (c) the PyPy authors (see reference/pypy/LICENSE).
The MIT License
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:
The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.
THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE.
"""


def _extrema(values):
    low=high=values[0]
    for value in values[1:]:
        if value<low:low=value
        if value>high:high=value
    return low,high


def arithmetic_range(name, a, b, c, d):
    """Return mathematical bounds. Callers guard invalid shifts and zero divisors."""
    if name=='add':return a+c,b+d
    if name=='sub':return a-d,b-c
    if name=='mul':
        products=(a*c,a*d,b*c,b*d)
        return _extrema(products)
    if name=='floordiv':
        divisors=tuple(v for v in (c,d,-1,1) if v and c<=v<=d)
        outputs=tuple(x//y for x in (a,b) for y in divisors)
        return _extrema(outputs)
    if name=='mod':
        if a==b and c==d:return a%c,a%c
        return (c+1 if c<0 else 0),(d-1 if d>0 else 0)
    if name=='lshift':
        outputs=(a<<c,a<<d,b<<c,b<<d)
        return _extrema(outputs)
    raise ValueError('not arithmetic')
