
#include "bm25_index.h"
#include <cmath>
#include <sstream>
#include <algorithm>

BM25Index::BM25Index(double k1, double b) : k1_(k1), b_(b) {}

void BM25Index::build(const std::vector<std::string>& documents) {
    docs_.clear();
    doc_freq_.clear();
    total_docs_ = documents.size();
    size_t total_len = 0;

    for (const auto& doc : documents) {
        DocStats stat;
        stat.length = 0;
        std::istringstream iss(doc);
        std::string word;
        while (iss >> word) {
            stat.term_freq[word]++;
            stat.length++;
        }
        docs_.push_back(stat);
        total_len += stat.length;
        for (const auto& [term, _] : stat.term_freq) {
            doc_freq_[term]++;
        }
    }
    avg_doc_len_ = total_docs_ > 0 ? static_cast<double>(total_len) / total_docs_ : 0.0;
}

std::vector<double> BM25Index::get_scores(const std::vector<std::string>& query_terms) const {
    std::vector<double> scores(total_docs_, 0.0);
    if (total_docs_ == 0) return scores;

    for (const auto& term : query_terms) {
        auto it = doc_freq_.find(term);
        if (it == doc_freq_.end()) continue;
        size_t df = it->second;
        double idf = std::log((total_docs_ - df + 0.5) / (df + 0.5) + 1.0);
        for (size_t i = 0; i < total_docs_; ++i) {
            const auto& doc = docs_[i];
            auto tf_it = doc.term_freq.find(term);
            if (tf_it == doc.term_freq.end()) continue;
            double tf = tf_it->second;
            double numerator = tf * (k1_ + 1.0);
            double denominator = tf + k1_ * (1.0 - b_ + b_ * (doc.length / avg_doc_len_));
            scores[i] += idf * numerator / denominator;
        }
    }
    return scores;
}