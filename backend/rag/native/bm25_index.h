#pragma once
#include <string>
#include <vector>
#include <unordered_map>

class BM25Index {
public:
    BM25Index(double k1 = 1.5, double b = 0.75);
    void build(const std::vector<std::string>& documents);
    std::vector<double> get_scores(const std::vector<std::string>& query_terms) const;
    size_t size() const { return docs_.size(); }

private:
    struct DocStats {
        size_t length;
        std::unordered_map<std::string, size_t> term_freq;
    };
    std::vector<DocStats> docs_;
    std::unordered_map<std::string, size_t> doc_freq_;
    size_t total_docs_ = 0;
    double avg_doc_len_ = 0.0;
    double k1_, b_;
};