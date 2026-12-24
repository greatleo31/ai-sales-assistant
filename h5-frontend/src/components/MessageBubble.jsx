import React, { memo, useState } from 'react';
import { CustomerRichText } from '../utils/streamSanitizer';
import KGCausalCard from './KGCausalCard.jsx';
import TradeoffMatrixCard from './TradeoffMatrixCard.jsx';
import { IconThumbUp, IconThumbDown, IconRetry, IconShieldCheck, AssistantSmallAvatar } from './H5Icons.jsx';
import {
  AssistantPresetGrayTabs,
  ProductGenUICard,
  RelaxationGenUICard,
  WishlistGenUICard,
  OrderAftersalesGenUICard,
} from './ChatCards.jsx';

const STREAM_STAGES = [
  { key: 'analyzing', label: '理解需求' },
  { key: 'retrieving', label: '图谱筛查' },
  { key: 'generating', label: '生成建议' },
];

function resolveStageIndex(status) {
  if (status === 'generating' || status === 'verifying') return 2;
  if (status === 'retrieving' || status === 'kg_reasoning') return 1;
  return 0;
}

function MessageBubble({
  msg,
  isCurrentStreaming,
  sessionId,
  onSendMessage,
  onOpenSheet,
  onFeedback,
  onRetry,
}) {
  const [productViewTab, setProductViewTab] = useState('products'); // 'products' | 'tradeoff'

  if (msg.role === 'user') {
    return (
      <div className="hg-msg-row user">
        {msg.sentImage && (
          <div className="hg-user-sent-image-wrap">
            <img
              className="hg-user-sent-image"
              src={msg.sentImage}
              alt="用户上传图片"
            />
            <span className="hg-user-vision-badge">视觉识图</span>
          </div>
        )}
        <div className="hg-bubble-user">{msg.text}</div>
        {msg.sentProducts && msg.sentProducts.length > 0 && (
          <div className="hg-user-sent-skus">
            <div className="hg-user-sku-thumbs">
              {msg.sentProducts.map((sp) => (
                <div key={sp.id} className="hg-user-sku-box">
                  <img src={sp.image} alt={sp.title} />
                  <span className="hg-user-sku-price">¥{sp.price}</span>
                </div>
              ))}
            </div>
            <span className="hg-user-sku-caption">
              发送{msg.sentProducts.length}款商品
            </span>
          </div>
        )}
      </div>
    );
  }

  const cards = msg.uiCards || {};
  const isRelaxed = msg.decisionMeta?.constraint_status === 'relaxed';
  const maxBudget = msg.decisionMeta?.extracted_constraints?.max_price;
  const subCategory = msg.decisionMeta?.extracted_constraints?.sub_category;
  const showCards = !isCurrentStreaming;

  const prodList = Array.isArray(cards.product_cards) ? cards.product_cards : [];
  const hasProductCards = prodList.length > 0;
  const hasRelaxationCard = isRelaxed && prodList.length >= 2;
  const hasTradeoffCard = Boolean(
    cards.tradeoff_card && Array.isArray(cards.tradeoff_card.candidates) && cards.tradeoff_card.candidates.length > 0
  );
  const canSwitchProductAndTradeoff = (hasProductCards || hasRelaxationCard) && hasTradeoffCard;
  const activeStageIdx = resolveStageIndex(msg.agentStatus?.status);
  const waitingForFirstDelta = isCurrentStreaming && (!msg.text || msg.text.trim().length === 0);

  return (
    <div className="hg-msg-row assistant">
      <div className="hg-assistant-header">
        <AssistantSmallAvatar />
        <span className="hg-assistant-name">AI购物助手</span>
      </div>

      <div className="hg-bubble-assistant">
        {/* 流式首字等待阶段进度条 + 已初筛商品轻量提示 */}
        {waitingForFirstDelta && (
          <div className="hg-stage-wrap">
            <div className="hg-stage-stepper" aria-label="选品推理进度">
              {STREAM_STAGES.map((st, sIdx) => {
                const stateCls =
                  sIdx < activeStageIdx ? 'done' : sIdx === activeStageIdx ? 'active' : 'pending';
                return (
                  <div key={st.key} className={`hg-stage-step ${stateCls}`}>
                    <span className="hg-stage-dot">{sIdx < activeStageIdx ? '✓' : sIdx + 1}</span>
                    <span className="hg-stage-label">{st.label}</span>
                  </div>
                );
              })}
            </div>
            <div className="hg-agent-status-bubble">
              <span className="hg-agent-status-sparkle">◆</span>
              <span className="hg-agent-status-text">
                {msg.agentStatus?.text || '惠购小助手正在努力查询中...'}
              </span>
              <span className="hg-agent-status-pulse" />
            </div>
            {hasProductCards && (
              <div className="hg-stage-preview-hint">
                已初筛出 {prodList.length} 款匹配商品，正在整理选购建议…
              </div>
            )}
          </div>
        )}

        {(msg.groundingPatched || msg.uiCardsSynced) && (
          <div className="hg-grounding-tag">
            <IconShieldCheck />
            <span>已通过真源数值校验</span>
            {msg.uiCardsSynced && <span className="hg-sync-tag">卡片已同步</span>}
          </div>
        )}

        <div className="hg-clean-text">
          <CustomerRichText
            text={msg.text || ''}
            isStreaming={isCurrentStreaming}
          />
        </div>

        {msg.presetType && (
          <AssistantPresetGrayTabs
            presetType={msg.presetType}
            onSendPrompt={onSendMessage}
            onOpenSheet={onOpenSheet}
          />
        )}

        {showCards && (
          <div
            className="hg-gen-ui-cards-container"
            data-card-types="price_explain_card,kg_reasoning_card,tradeoff_card"
          >
            {cards.kg_reasoning_card && (
              <KGCausalCard card={cards.kg_reasoning_card} />
            )}

            {cards.wishlist_card && (
              <WishlistGenUICard
                card={cards.wishlist_card}
                sessionId={sessionId}
              />
            )}

            {/* 商品推荐与参数对比二元 Tab 合并视图（消除同组商品双份堆叠） */}
            {canSwitchProductAndTradeoff ? (
              <div className="hg-merged-product-panel">
                <div className="hg-card-switcher" role="tablist" aria-label="商品视图切换">
                  <button
                    type="button"
                    role="tab"
                    aria-selected={productViewTab === 'products'}
                    className={`hg-card-switch-btn ${productViewTab === 'products' ? 'active' : ''}`}
                    onClick={() => setProductViewTab('products')}
                  >
                    {hasRelaxationCard ? '折中方案' : `推荐款式 (${prodList.slice(0, 3).length})`}
                  </button>
                  <button
                    type="button"
                    role="tab"
                    aria-selected={productViewTab === 'tradeoff'}
                    className={`hg-card-switch-btn ${productViewTab === 'tradeoff' ? 'active' : ''}`}
                    onClick={() => setProductViewTab('tradeoff')}
                  >
                    参数与取舍对比
                    {Array.isArray(cards.tradeoff_card.key_diffs) && cards.tradeoff_card.key_diffs.length > 0
                      ? ` (${cards.tradeoff_card.key_diffs.length}项)`
                      : ''}
                  </button>
                </div>

                {productViewTab === 'tradeoff' ? (
                  <TradeoffMatrixCard
                    card={cards.tradeoff_card}
                    onSelectPrompt={onSendMessage}
                  />
                ) : hasRelaxationCard ? (
                  <RelaxationGenUICard
                    products={prodList}
                    maxBudget={maxBudget}
                    subCategory={subCategory}
                    onSendPrompt={onSendMessage}
                  />
                ) : (
                  <ProductGenUICard
                    products={prodList}
                    priceCards={cards.price_explain_cards}
                  />
                )}
              </div>
            ) : (
              <>
                {hasTradeoffCard && (
                  <TradeoffMatrixCard
                    card={cards.tradeoff_card}
                    onSelectPrompt={onSendMessage}
                  />
                )}
                {hasRelaxationCard ? (
                  <RelaxationGenUICard
                    products={prodList}
                    maxBudget={maxBudget}
                    subCategory={subCategory}
                    onSendPrompt={onSendMessage}
                  />
                ) : (
                  hasProductCards && (
                    <ProductGenUICard
                      products={prodList}
                      priceCards={cards.price_explain_cards}
                    />
                  )
                )}
              </>
            )}

            {((cards.order_cards && cards.order_cards.length > 0) || cards.aftersales_card) && (
              <OrderAftersalesGenUICard
                orderCards={cards.order_cards}
                aftersalesCard={cards.aftersales_card}
              />
            )}
          </div>
        )}

        {msg.text && !isCurrentStreaming && (
          <div className="hg-card-footer-bar">
            <div className="hg-card-footer-left">
              <button
                type="button"
                className={`hg-icon-square-btn ${msg.feedback === 'like' ? 'active' : ''}`}
                aria-label="点赞"
                onClick={() => onFeedback(msg, 'like')}
              >
                <IconThumbUp />
              </button>
              <button
                type="button"
                className={`hg-icon-square-btn ${msg.feedback === 'dislike' ? 'active' : ''}`}
                aria-label="不满意"
                onClick={() => onFeedback(msg, 'dislike')}
              >
                <IconThumbDown />
              </button>
            </div>

            <button
              type="button"
              className="hg-retry-btn"
              onClick={() => onRetry(msg)}
            >
              <IconRetry />
              <span>重答</span>
            </button>
          </div>
        )}
      </div>

      {!isCurrentStreaming && msg.followupPills && msg.followupPills.length > 0 && (
        <div className="hg-followup-row">
          {msg.followupPills.slice(0, 2).map((pill, i) => (
            <button
              key={i}
              type="button"
              className="hg-followup-btn"
              onClick={() => onSendMessage(pill)}
            >
              {pill}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export default memo(MessageBubble);
