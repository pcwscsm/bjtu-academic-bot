"""
BJTU CAS 模拟登录。

参考 Kotlin `MisDataManager.java` 的 login() 流程:
    1. GET https://mis.bjtu.edu.cn/auth/sso/?next=/  → 重定向到 cas
    2. GET cas 登录页 → 拿到 captcha_0 (id) 和 csrfmiddlewaretoken
    3. GET cas image/{captcha_0}/  → 拿到验证码图片
    4. 神经网络识别(原 Kotlin 用 ONNX,这里换成 ddddocr,已支持 BJTU 这种算式题)
    5. POST cas auth/login/?next=... 提交表单
    6. 成功后 OkHttp 自动跟随重定向到 mis.bjtu.edu.cn/home/
    7. 后续要访问 aa.bjtu.edu.cn 时还需走 mis 跳转(aaLogin)

关键点:cookies 必须在整个会话中保持,所以用 requests.Session。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass

import requests
from bs4 import BeautifulSoup

log = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)


@dataclass
class StudentInfo:
    name: str
    role: str
    department: str


class BjtuLoginError(Exception):
    pass


class BjtuSession:
    """
    一个完整登录态的会话。持有 requests.Session,内含三个域的 cookie:
    - cas.bjtu.edu.cn   (统一认证)
    - mis.bjtu.edu.cn   (个人门户)
    - aa.bjtu.edu.cn    (教务系统,作业/成绩/考试在这里)
    - 123.121.147.7:88  (智慧课程平台,有些课程通知在这里)
    """

    def __init__(self, stu_id: str, password: str) -> None:
        self.stu_id = stu_id
        self.password = password
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        self.info: StudentInfo | None = None
        self._aa_logged_in = False
        self._captcha_solver = None

    def _solve_captcha(self, image_bytes: bytes) -> str:
        """
        BJTU 的验证码是简单算式(如 "3+5=?"),需要计算结果。
        ddddocr 能识别字符串,我们再用 eval 计算。

        实战经验:ddddocr 偶尔把 "3-1" 识别成 "31"(减号丢了),
        把 "5-2" 识别成 "52" 之类,几乎一定是减号被识别成空白。
        所以当结果是纯两位数字时,默认按 "前减后" 处理。
        这条回退已经在实际登录里被验证有效。
        """
        if self._captcha_solver is None:
            # 延迟导入,允许没装 ddddocr 时优雅报错
            try:
                import ddddocr
            except ImportError as e:
                raise BjtuLoginError(
                    "需要安装 ddddocr 来识别验证码: pip install ddddocr"
                ) from e
            self._captcha_solver = ddddocr.DdddOcr(show_ad=False)

        raw = self._captcha_solver.classification(image_bytes)
        log.debug("验证码原始识别: %s", raw)

        normalized = self._normalize_captcha_text(raw)
        log.debug("验证码标准化后: %s", normalized)

        try:
            ans = self._eval_captcha_expr(normalized)
            return str(ans)
        except Exception as e:
            raise BjtuLoginError(
                f"无法计算验证码 raw={raw!r} normalized={normalized!r}: {e}"
            ) from e

    @staticmethod
    def _normalize_captcha_text(raw: str) -> str:
        """
        字符替换 + 只留数字和运算符 + 剥掉首尾悬挂运算符。

        实战经验:ddddocr 经常把 BJTU 验证码里的 `?` 和 `=` 识别成 `-`,
        导致诸如 `6+6=?` 被识别成 `6+6-`,`?-1*5=?` 被识别成 `-1*5-`。
        所以 normalize 之后要把首尾的悬挂运算符剥掉,这是合法操作:
          - 末尾不可能是运算符(算式不会以 + - * / 结尾)
          - 开头不可能是运算符(算式不会以这些开头,负数被规则排除)
        """
        text = (
            raw.replace("=", "")
            .replace("?", "")
            .replace("x", "*")
            .replace("X", "*")
            .replace("×", "*")
            .replace("÷", "/")
            .replace(" ", "")
            .strip()
        )
        text = re.sub(r"[^\d\+\-\*/]", "", text)
        # 剥首尾悬挂运算符(可能不止一个,如 `-1*5-` 头一个 `-` 被剥后没问题)
        text = text.lstrip("+-*/").rstrip("+-*/")
        return text

    @staticmethod
    def _eval_captcha_expr(text: str) -> int:
        """
        计算验证码表达式。
        关键回退:纯两位数字 → 按 "前 - 后" 处理(ddddocr 把 - 吞掉的高发场景)。
        三位及以上的纯数字不做拆分(歧义太大,宁可报错重试)。
        """
        if not text:
            raise ValueError("空字符串")

        # 路径 1: 已含运算符,直接 eval
        if any(op in text for op in "+-*/"):
            # 但要排除以运算符开头(如 "-5",通常说明前面那个数被吞了)
            if text[0] in "+-*/":
                raise ValueError(f"表达式以运算符开头: {text}")
            return int(eval(text, {"__builtins__": {}}, {}))

        # 路径 2: 纯数字
        if text.isdigit():
            if len(text) == 1:
                # 单数字直接当答案
                return int(text)
            if len(text) == 2:
                # 经验回退:两位数字 = 前 - 后
                a, b = int(text[0]), int(text[1])
                log.info("验证码回退到减法: %s -> %d - %d = %d",
                         text, a, b, a - b)
                return a - b
            # 三位及以上不敢拆,报错让上层重试
            raise ValueError(f"无法处理的纯数字串: {text}")

        raise ValueError(f"未知格式: {text}")

    def _clear_cas_cookies(self) -> None:
        """清理 cas.bjtu.edu.cn 域下的所有 cookie。"""
        # requests 的 RequestsCookieJar 没有按 domain 直接清的 API,
        # 用反向构造 jar 的方式
        keep = []
        for c in self.session.cookies:
            if "cas.bjtu.edu.cn" not in (c.domain or ""):
                keep.append(c)
        self.session.cookies.clear()
        for c in keep:
            self.session.cookies.set_cookie(c)

    def login(self, max_attempts: int = 5) -> StudentInfo:
        """
        完成 mis 登录,返回学生信息。

        验证码识别本身有失败率(尤其是减号被吞导致的两位数字回退,
        虽然回退正确率不低但偶尔仍会错),所以默认重试 max_attempts 次。
        每次重试会刷新一张新的验证码。
        """
        log.info("开始登录 BJTU CAS, 学号 %s", self.stu_id)

        last_err: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                return self._try_login_once()
            except BjtuLoginError as e:
                last_err = e
                msg = str(e)
                # 仅对"验证码错误 / 计算失败"类的错误重试,
                # 账号密码错则立刻退出,避免被风控
                retryable = (
                    "验证码" in msg
                    or "无法计算验证码" in msg
                    or "captcha" in msg.lower()
                )
                if not retryable:
                    raise
                log.warning(
                    "第 %d 次登录失败(可重试): %s", attempt, e
                )
                if attempt < max_attempts:
                    # 清理 cas 域 cookie,避免上一次的 csrf token 干扰
                    self._clear_cas_cookies()
                    time.sleep(0.5)

        # 重试用完
        raise BjtuLoginError(
            f"重试 {max_attempts} 次后仍失败: {last_err}"
        )

    def _try_login_once(self) -> StudentInfo:
        """单次登录尝试。"""
        # Step 1: 触发 SSO 跳转
        r1 = self.session.get(
            "https://mis.bjtu.edu.cn/auth/sso/?next=/",
            allow_redirects=True,
        )
        # 如果直接落到了 mis home,说明已经有 cookie 了
        if r1.url == "https://mis.bjtu.edu.cn/home/":
            self.info = self._parse_home(r1.text)
            log.info("已是登录态,直接复用")
            return self.info

        # 否则现在 url 应该是 cas 登录页
        cas_login_url = r1.url
        if "cas.bjtu.edu.cn" not in cas_login_url:
            raise BjtuLoginError(f"未跳转到 CAS, 实际 URL: {cas_login_url}")

        # Step 2: 解析 cas 登录页
        soup = BeautifulSoup(r1.text, "html.parser")
        captcha_input = soup.select_one("input#id_captcha_0")
        csrf_input = soup.select_one("input[name=csrfmiddlewaretoken]")
        if not captcha_input or not csrf_input:
            raise BjtuLoginError("CAS 登录页结构异常,找不到验证码或 csrf token")
        captcha_key = captcha_input["value"]
        csrf_token = csrf_input["value"]

        # Step 3: 拿验证码图
        r_img = self.session.get(
            f"https://cas.bjtu.edu.cn/image/{captcha_key}/"
        )
        if not r_img.ok:
            raise BjtuLoginError(f"获取验证码图失败: {r_img.status_code}")

        # Step 4: 识别 + 计算
        captcha_ans = self._solve_captcha(r_img.content)
        log.debug("验证码答案: %s", captcha_ans)

        # Step 5: POST 登录
        next_url = cas_login_url.split("next=", 1)[1]
        form = {
            "csrfmiddlewaretoken": csrf_token,
            "captcha_0": captcha_key,
            "captcha_1": captcha_ans,
            "loginname": self.stu_id,
            "password": self.password,
        }
        r_login = self.session.post(
            f"https://cas.bjtu.edu.cn/auth/login/?next={next_url}",
            data=form,
            headers={
                "Referer": cas_login_url,
                "Origin": "https://cas.bjtu.edu.cn",
            },
            allow_redirects=True,
        )

        if r_login.url != "https://mis.bjtu.edu.cn/home/":
            # 有可能是验证码错误,失败页面会含 "验证码" / "用户名或密码"
            soup_err = BeautifulSoup(r_login.text, "html.parser")
            err = soup_err.select_one(".errorlist") or soup_err.select_one(
                ".error"
            )
            msg = err.get_text(strip=True) if err else f"final url: {r_login.url}"
            raise BjtuLoginError(f"登录失败: {msg}")

        self.info = self._parse_home(r_login.text)
        log.info("登录成功: %s", self.info)
        return self.info

    def _parse_home(self, html: str) -> StudentInfo:
        soup = BeautifulSoup(html, "html.parser")
        name_el = soup.select_one(".name_right > h3 > a")
        if not name_el:
            raise BjtuLoginError("home 页结构异常,找不到姓名")
        name = name_el.get_text(strip=True).split(",")[0].split(",")[0]
        role_el = soup.select_one(".name_right .nr_con span")
        # 简化:不强求三段式,有就填
        role = ""
        dept = ""
        for span in soup.select(".name_right .nr_con span"):
            t = span.get_text(strip=True)
            if t.startswith("身份"):
                role = t.replace("身份:", "").replace("身份:", "")
            elif t.startswith("部门"):
                dept = t.replace("部门:", "").replace("部门:", "")
        return StudentInfo(name=name, role=role, department=dept)

    def ensure_aa_login(self) -> None:
        """
        访问 aa.bjtu.edu.cn 之前必须先走一次 mis -> aa 的 SSO 跳转,
        否则 aa 会重定向到登录页。
        """
        if self._aa_logged_in:
            return
        log.info("初始化 aa.bjtu.edu.cn 会话")
        # 参考 aaLogin: GET mis/module/module/10/  → 拿到一个 form, action 是 aa 登录入口
        r = self.session.get("https://mis.bjtu.edu.cn/module/module/10/")
        soup = BeautifulSoup(r.text, "html.parser")
        form = soup.select_one("form#redirect")
        if form is None:
            # 有可能直接重定向到了 aa
            if "aa.bjtu.edu.cn" in r.url:
                self._aa_logged_in = True
                return
            raise BjtuLoginError("aa 登录跳转失败,找不到 redirect 表单")
        action = form["action"]
        r2 = self.session.get(action + "?", headers={
            "Referer": "https://mis.bjtu.edu.cn/module/module/10/"
        })
        if "aa.bjtu.edu.cn" not in r2.url:
            raise BjtuLoginError(f"aa 登录失败,最终 URL: {r2.url}")
        self._aa_logged_in = True
        log.info("aa.bjtu.edu.cn 会话就绪")

    # 给 source 用的 helpers
    def get(self, url: str, **kwargs) -> requests.Response:
        return self.session.get(url, **kwargs)

    def post(self, url: str, **kwargs) -> requests.Response:
        return self.session.post(url, **kwargs)