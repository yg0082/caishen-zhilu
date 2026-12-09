"""Platt 校准器 (A股决策大模型 · 第二期第 1 轮, 2026-12-01 切入)。

把 LightGBM 原始概率 prob_raw 映射为可信的上涨概率, 只用于展示;
选股不依赖它 (选股按 prob_raw 排序取前 10, 无阈值)。

方法 (报告 backtest-report-phase2.md 第 2 节, M2):
  LogisticRegression(C=1e6) 拟合 logit(prob_raw) -> label_oc,
  输出截断到 [0.02, 0.98]。无历史样本外时用恒等映射 (只截断)。

本模块必须同时被 train_live_daily.py (训练/落盘) 与 score_daily.py
(加载/调用) import, 所以 calibrator.pkl 里存的就是这个类的对象。
不要把类定义挪进任一脚本: pickle 按模块名找类, 定义在 __main__ 里
另一边反序列化会失败。
"""
import numpy as np

LO, HI = 0.02, 0.98
_EPS = 1e-6


def logit(p):
    """logit, 输入截断到 (1e-6, 1-1e-6) 防溢出。"""
    p = np.clip(np.asarray(p, dtype=np.float64), _EPS, 1.0 - _EPS)
    return np.log(p / (1.0 - p))


def _sigmoid(z):
    return 1.0 / (1.0 + np.exp(-np.asarray(z, dtype=np.float64)))


class PlattCalibrator:
    """coef_ / intercept_ 为 None 时是恒等映射 (只截断)。"""

    def __init__(self, coef=None, intercept=None):
        self.coef_ = None if coef is None else float(coef)
        self.intercept_ = None if intercept is None else float(intercept)

    def predict(self, prob_raw):
        p = np.asarray(prob_raw, dtype=np.float64)
        if self.coef_ is None:
            return np.clip(p, LO, HI)
        return np.clip(
            _sigmoid(self.intercept_ + self.coef_ * logit(p)), LO, HI)
