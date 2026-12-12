import React from 'react';

/* ==========================================================================
   1. 精简矢量图标库（严格克制，仅用于顶栏、卡片底部拇指/重答、输入框与订单弹窗）
   ========================================================================== */
export const IconMore = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="currentColor">
    <circle cx="5" cy="12" r="1.8" />
    <circle cx="12" cy="12" r="1.8" />
    <circle cx="19" cy="12" r="1.8" />
  </svg>
);

export const IconBack = () => (
  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M19 12H5M12 19l-7-7 7-7" />
  </svg>
);

export const IconSearchBadge = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="11" cy="11" r="7" />
    <path d="m20 20-3.5-3.5" />
  </svg>
);

export const IconOrderBadge = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" />
    <path d="m3.3 7 8.7 5 8.7-5" />
  </svg>
);

export const IconCouponBadge = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.3" strokeLinecap="round" strokeLinejoin="round">
    <path d="M8 7h8M8 11h8M12 7v10M9 4h6l3 3v13a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V7l3-3Z" />
  </svg>
);

export const IconMsgBadge = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z" />
  </svg>
);

export const IconThumbUp = () => (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
    <path d="M7 10v12" />
    <path d="M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z" />
  </svg>
);

export const IconThumbDown = () => (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
    <path d="M17 14V2" />
    <path d="M9 18.12 10 14H4.17a2 2 0 0 1-1.92-2.56l2.33-8A2 2 0 0 1 6.5 2H20a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-2.76a2 2 0 0 0-1.79 1.11L12 22a3.13 3.13 0 0 1-3-3.88Z" />
  </svg>
);

export const IconRetry = () => (
  <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8" />
    <path d="M3 3v5h5" />
  </svg>
);

export const IconArrowDown = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 5v14M19 12l-7 7-7-7" />
  </svg>
);

export const IconVoice = () => (
  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#23262B" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="12" r="9" />
    <path d="M9.5 9.5a3.5 3.5 0 0 1 0 5M12.5 7.5a6 6 0 0 1 0 9" />
    <circle cx="7.5" cy="12" r="0.8" fill="#23262B" />
  </svg>
);

export const IconBagPlus = ({ size = 22 }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="#23262B" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M6 2 3 6v14a2 2 0 0 0 2 2h9" />
    <path d="M3 6h18" />
    <path d="M16 10a4 4 0 0 1-8 0" />
    <path d="M19 15v6M16 18h6" />
  </svg>
);

export const IconCamera = ({ size = 26 }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="#23262B" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3z" />
    <circle cx="12" cy="13" r="3.5" />
  </svg>
);

export const IconPhoto = ({ size = 26 }) => (
  <svg width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="#23262B" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <rect x="3" y="3" width="18" height="18" rx="2.5" ry="2.5" />
    <circle cx="8.5" cy="8.5" r="1.6" />
    <path d="m21 15-5-5L5 21" />
  </svg>
);

export const IconPlusCircle = () => (
  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#23262B" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="12" r="9" />
    <path d="M12 8v8M8 12h8" />
  </svg>
);

export const IconCloseCircle = () => (
  <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="#23262B" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="12" r="9" />
    <path d="m15 9-6 6M9 9l6 6" />
  </svg>
);

/* 首屏大插画与回答卡片左上角圆形助手头像 */
export const HuigouAssistantIllustration = () => (
  <svg className="hg-mascot-svg" viewBox="0 0 150 130" fill="none" xmlns="http://www.w3.org/2000/svg">
    <circle cx="84" cy="72" r="46" fill="#FFEFE5" />
    <path d="M30 48L33 41L36 48L43 51L36 54L33 61L30 54L23 51L30 48Z" fill="#FFA928" />
    <circle cx="124" cy="36" r="14" fill="#FF661A" />
    <text x="124" y="40" textAnchor="middle" fill="#FFFFFF" fontSize="11" fontWeight="700" fontFamily="Outfit, sans-serif">Hi</text>
    <path d="M50 124C52 98 66 86 84 86C102 86 116 98 118 124H50Z" fill="#FFFFFF" stroke="#E7E9EE" strokeWidth="1.5" />
    <path d="M58 92C66 85 102 85 110 92L103 114L84 103L65 114L58 92Z" fill="#FF7315" />
    <path d="M77 98L72 122H82L84 104L86 122H96L91 98H77Z" fill="#F25D07" />
    <rect x="78" y="72" width="12" height="16" rx="6" fill="#FAD5C0" />
    <ellipse cx="84" cy="54" rx="21" ry="23" fill="#FCE0CE" />
    <circle cx="84" cy="24" r="9" fill="#232226" />
    <path d="M76 28C81 26 87 26 92 28" stroke="#FF7315" strokeWidth="3" strokeLinecap="round" />
    <path d="M63 52C63 35 73 27 84 27C95 27 105 35 105 52C102 42 93 37 84 37C75 37 66 42 63 52Z" fill="#232226" />
    <path d="M73 49C75 47 78 47 80 49" stroke="#232226" strokeWidth="1.8" strokeLinecap="round" />
    <path d="M88 49C90 47 93 47 95 49" stroke="#232226" strokeWidth="1.8" strokeLinecap="round" />
    <circle cx="76.5" cy="53.5" r="2" fill="#232226" />
    <circle cx="91.5" cy="53.5" r="2" fill="#232226" />
    <path d="M79 63C82 66 86 66 89 63" stroke="#D96B4E" strokeWidth="2" strokeLinecap="round" />
    <path d="M41 74C44 68 49 69 51 75L55 89L43 93L38 80C37 77 39 75 41 74Z" fill="#FCE0CE" />
  </svg>
);

export const AssistantSmallAvatar = () => (
  <div className="hg-avatar-circle">
    <svg width="30" height="30" viewBox="52 18 64 88" fill="none" xmlns="http://www.w3.org/2000/svg">
      <circle cx="84" cy="62" r="32" fill="#FFEFE5" />
      <path d="M56 106C58 88 68 80 84 80C100 80 110 88 112 106H56Z" fill="#FFFFFF" />
      <path d="M62 84C68 79 100 79 106 84L100 102L84 94L68 102L62 84Z" fill="#FF7315" />
      <rect x="79" y="68" width="10" height="14" rx="5" fill="#FAD5C0" />
      <ellipse cx="84" cy="52" rx="18" ry="20" fill="#FCE0CE" />
      <circle cx="84" cy="26" r="8" fill="#232226" />
      <path d="M66 50C66 35 74 28 84 28C94 28 102 35 102 50C99 41 92 37 84 37C76 37 69 41 66 50Z" fill="#232226" />
      <circle cx="77.5" cy="52" r="1.8" fill="#232226" />
      <circle cx="90.5" cy="52" r="1.8" fill="#232226" />
      <path d="M80 60C82.5 62.5 85.5 62.5 88 60" stroke="#D96B4E" strokeWidth="1.8" strokeLinecap="round" />
    </svg>
  </div>
);

/* ==========================================================================
   2. 首屏横向商品导购卡片与「已购买 / 购物车」半屏弹窗真实数据源
   ========================================================================== */

export const IconMemory = () => (
  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 2a4 4 0 0 1 4 4v1a3 3 0 0 1 2 5.2A4 4 0 0 1 16 19v1a2 2 0 0 1-4 0V2z" />
    <path d="M12 2a4 4 0 0 0-4 4v1a3 3 0 0 0-2 5.2A4 4 0 0 0 8 19v1a2 2 0 0 0 4 0V2z" />
  </svg>
);

export const IconShieldCheck = () => (
  <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
    <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
    <path d="M9 12l2 2 4-4" />
  </svg>
);
