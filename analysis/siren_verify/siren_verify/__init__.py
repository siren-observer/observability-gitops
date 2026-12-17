"""siren_verify: 让时序相关/因果结论可验证的最小工具集。

设计原则：每个结论都必须带上 (效应量, 与之匹配的零假设下的 p 值, 多重检验后的 q 值,
稳健性检查结果)，并落到证据等级上，而不是只给一个相关系数。
"""
from .stats import pearson, spearman, effective_n, prewhiten, xcorr_max
from .surrogates import circular_shift, block_bootstrap, iaaft, phase_randomize
from .tests import corr_test, CORR_METHODS
from .multiple import bonferroni, holm, bh, by, storey_q
from .granger import granger_test
from .te import transfer_entropy, te_test
from .commonmode import cochange_test, common_factor_share, partial_corr
from .evidence import grade, split_half_replicates
from .api import verify_pair, verify_batch, BLOCKERS, intervention_check
