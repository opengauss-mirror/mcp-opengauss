/*
 * Copyright (c) 2026 Huawei Technologies Co., Ltd.
 * mcp-opengauss is licensed under Mulan PSL v2.
 * You can use this software according to the terms and conditions of the Mulan PSL v2.
 * You may obtain a copy of Mulan PSL v2 at:
 *          http://license.coscl.org.cn/MulanPSL2
 * THIS SOFTWARE IS PROVIDED ON AN "AS IS" BASIS, WITHOUT WARRANTIES OF ANY KIND,
 * EITHER EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO NON-INFRINGEMENT,
 * MERCHANTABILITY OR FIT FOR A PARTICULAR PURPOSE.
 * See the Mulan PSL v2 for more details.
 */

package org.opengauss.migrationmcp.entity;

import com.fasterxml.jackson.annotation.JsonIgnoreProperties;
import lombok.Data;

import java.util.List;

/**
 * 目标端数据库集群
 * 目标端数据库类型为openGauss
 */
@Data
@JsonIgnoreProperties(ignoreUnknown = true)
public class TargetDatabaseClusterVo {
    // 集群ID
    private String clusterId;

    // 集群名称
    private String clusterName;

    // 集群的数据库节点列表
    private List<TargetDatabaseVo> clusterNodes;
}
